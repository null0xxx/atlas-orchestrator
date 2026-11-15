"""The release gate refuses a host claim that has no evidence bound to the release (A11, #39).

Every guard in ``scripts/hostevidence.py`` has a test here that breaks the thing it
guards and asserts the gate says so (rule 1.2). The end-to-end classes build real
throwaway git repositories, because the SHA binding is a statement about git
history; the agy and pre-push classes EXECUTE a fake ``agy`` and the real hook with a
stub ``make`` instead of mocking ``subprocess``.

Acceptance criteria (#39) and the tests that carry them:

* README or manifests claim Antigravity support without evidence -> fail:
  ``TestGateEndToEnd.test_supported_without_a_record_fails``,
  ``TestClaimScan`` (prose, tables, structural manifest scan, GLOSSARY).
* Evidence for a different SHA does not satisfy the gate:
  ``TestGateEndToEnd.test_a_code_change_after_the_evidenced_commit_fails`` and siblings.
* Local CI green without ``agy``, NOT RUN recorded:
  ``TestAgyAbsent``, ``TestCommittedTree.test_the_real_tree_passes_in_ci_mode``.
* Strict validation and the native run on the same release candidate:
  ``TestEvidenceSchema.test_validate_at_a_different_commit_is_refused``,
  ``TestReleaseProcedure`` (the documented order, end to end).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from scripts import hostevidence as he  # noqa: E402

_REQUIRED = sorted(he.SCENARIO_KINDS)
_C = "a" * 40
_D = "b" * 64
_BUNDLE = "dist/antigravity"


def _claims(antigravity: str = "experimental", **extra) -> dict:
    out = {
        "schema": 1,
        "display_names": {"antigravity": "Antigravity CLI", "claude-code": "Claude Code"},
        "evidence_required": {"antigravity": {"bundle": _BUNDLE, "required_scenarios": list(_REQUIRED)}},
        "hosts": {"antigravity": antigravity, "claude-code": "supported", "codex": "supported",
                  "opencode": "supported"},
        "manifests": [".claude-plugin/*.json"],
    }
    out.update(extra)
    return out


def _scenario(name: str, commit: str, digest: str) -> dict:
    kind = he.SCENARIO_KINDS[name]
    runs = ["r-%s-1" % name, "r-%s-2" % name] if kind == "tworuns" else ["r-%s-1" % name]
    final = ["UNVERIFIED"] * len(runs) if kind in ("failing", "hostile") else ["VERIFIED"] * len(runs)
    sc = {
        "kind": kind, "result": "PASS", "reasons": [],
        "commands": {"a": "agy -p ..."}, "agy_exit": {"a": 0}, "interrupted": {},
        "run_ids": runs, "sessions": ["s-1"],
        "roles_models": [{"role": "context-scout", "model": "flash", "tier": "flash",
                          "tier_source": "host-requested-tier", "model_id": "unavailable",
                          "model_id_reason": "host exposes only requested tier, not resolved concrete model ID",
                          "dispatch_id": "c-1"},
                         {"role": "elite-coder", "model": "pro", "tier": "pro",
                          "tier_source": "host-requested-tier", "model_id": "unavailable",
                          "model_id_reason": "host exposes only requested tier, not resolved concrete model ID",
                          "dispatch_id": "c-2"}],
        "final_status": final, "evidence": ["out/x.ndjson"],
        "atlas_commit": commit, "bundle_tree_sha256": digest,
    }
    if kind == "complete":
        sc["ledger_copy"] = "out/happy/ledger"
        sc["stage_evidence"] = [{"run_id": runs[0], "legal": True,
                                 "stages": ["INIT", "TRIAGED", "GROUNDED", "CODED", "VERIFIED", "OUTPUT"]}]
    if kind == "resume":
        sc["agy_exit"] = {"a": -9, "resume": 0}
        sc["interrupted"] = {"a": "killed at CODED"}
    return sc


def _preflight() -> dict:
    return {"checks": {
        "install": {"result": "PASS", "reason": "listed", "skills": list(he.PREFLIGHT_SKILLS), "agents": 7},
        "agents": {"result": "PASS", "reason": "7 roles"},
        "ping": {"result": "PASS", "reason": "ok"},
        "conversation": {"result": "PASS", "reason": "ok"},
    }}


def _installer(commit: str) -> dict:
    return {"id": he.INSTALLER_ID, "command": he.INSTALLER_COMMAND, "exit": 0, "tests_run": 3,
            "skipped": 0, "output": "out/installer.out", "atlas_commit": commit}


def _record(commit: str, digest: str) -> dict:
    return {
        "atlas_commit": commit, "bundle_tree_sha256": digest,
        "agy": "REAL", "agy_version": "1.5.2", "auth_mode": "oauth", "environment": "disposable-vm",
        "validate": {"command": "agy plugin validate %s --strict --json" % _BUNDLE, "exit": 0,
                     "errors": 0, "warnings": 0, "atlas_commit": commit, "bundle_tree_sha256": digest},
        "preflight": _preflight(),
        "installer": _installer(commit),
        "scenarios": {n: _scenario(n, commit, digest) for n in _REQUIRED},
    }


class TestEvidenceSchema(unittest.TestCase):
    """Pure judgments over one record; each test breaks exactly one field."""

    spec = he.EVIDENCE_FLOOR["antigravity"]

    def problems(self, record):
        return he.evidence_problems(record, "antigravity", self.spec)

    def assertBlocked(self, record, needle):
        found = self.problems(record)
        self.assertTrue(any(needle in p for p in found), "%r not in %r" % (needle, found))

    def r(self):
        return _record(_C, _D)

    def test_a_complete_record_has_no_problems(self):
        self.assertEqual(self.problems(self.r()), [])

    def test_a_missing_top_level_key_is_refused(self):
        r = self.r()
        del r["installer"]
        self.assertBlocked(r, "missing key 'installer'")

    def test_a_short_commit_id_is_refused(self):
        r = self.r()
        r["atlas_commit"] = "abc123"
        self.assertBlocked(r, "is not a 40-hex commit id")

    def test_a_malformed_digest_is_refused(self):
        r = self.r()
        r["bundle_tree_sha256"] = "xyz"
        self.assertBlocked(r, "is not a sha256 hex digest")

    def test_an_empty_environment_is_refused(self):
        r = self.r()
        r["environment"] = " "
        self.assertBlocked(r, "environment is empty")

    def test_a_fake_agy_is_refused(self):
        r = self.r()
        r["agy"] = "FAKE"
        self.assertBlocked(r, "not a REAL agy")

    def test_a_fake_agy_version_is_refused(self):
        r = self.r()
        r["agy_version"] = "FAKE (1.5.2)"
        self.assertBlocked(r, "not a REAL agy")

    # -- validate
    def test_validate_exit_nonzero_is_refused(self):
        r = self.r()
        r["validate"]["exit"] = 1
        self.assertBlocked(r, "strict validation exit is 1, not 0")

    def test_validate_exit_false_is_not_zero(self):
        r = self.r()
        r["validate"]["exit"] = False
        self.assertBlocked(r, "strict validation exit is False")

    def test_validate_errors_are_refused(self):
        r = self.r()
        r["validate"]["errors"] = 2
        self.assertBlocked(r, "reported 2 errors")

    def test_validate_warnings_are_refused(self):
        r = self.r()
        r["validate"]["warnings"] = 1
        self.assertBlocked(r, "reported 1 warnings")

    def test_validate_without_counts_is_refused(self):
        r = self.r()
        del r["validate"]["warnings"]
        self.assertBlocked(r, "reported None warnings")

    def test_validate_without_strict_is_refused(self):
        r = self.r()
        r["validate"]["command"] = "agy plugin validate dist/antigravity --json"
        self.assertBlocked(r, "validate.command")

    def test_validate_with_an_extra_flag_is_refused(self):
        r = self.r()
        r["validate"]["command"] = "agy plugin validate dist/antigravity --strict --json --lenient"
        self.assertBlocked(r, "validate.command")

    def test_validate_of_another_directory_is_refused(self):
        r = self.r()
        r["validate"]["command"] = "agy plugin validate . --strict --json"
        self.assertBlocked(r, "validate.command")

    def test_validate_without_the_bundle_positional_is_refused(self):
        r = self.r()
        r["validate"]["command"] = "agy plugin validate --strict --json"
        self.assertBlocked(r, "validate.command")

    def test_validate_by_another_program_is_refused(self):
        r = self.r()
        r["validate"]["command"] = "echo plugin validate dist/antigravity --strict --json"
        self.assertBlocked(r, "validate.command")

    def test_validate_at_a_different_commit_is_refused(self):
        r = self.r()
        r["validate"]["atlas_commit"] = "c" * 40
        self.assertBlocked(r, "both must be the same release candidate")

    def test_validate_on_a_different_bundle_is_refused(self):
        r = self.r()
        r["validate"]["bundle_tree_sha256"] = "c" * 64
        self.assertBlocked(r, "strict validation saw bundle")

    # -- preflight
    def test_a_failed_preflight_check_is_refused(self):
        for check in he.PREFLIGHT_CHECKS:
            r = self.r()
            r["preflight"]["checks"][check]["result"] = "FAIL"
            self.assertBlocked(r, "check %s is 'FAIL'" % check)

    def test_a_missing_preflight_check_is_refused(self):
        r = self.r()
        del r["preflight"]["checks"]["conversation"]
        self.assertBlocked(r, "check conversation is None")

    def test_an_install_with_extra_skills_is_refused(self):
        r = self.r()
        r["preflight"]["checks"]["install"]["skills"].append("grill-me")
        self.assertBlocked(r, "not exactly")

    def test_an_install_with_six_agents_is_refused(self):
        r = self.r()
        r["preflight"]["checks"]["install"]["agents"] = 6
        self.assertBlocked(r, "install lists 6 agents")

    def test_an_install_without_structured_fields_is_refused(self):
        r = self.r()
        del r["preflight"]["checks"]["install"]["skills"]
        self.assertBlocked(r, "install lists skills None")

    # -- installer
    def test_installer_wrong_id_is_refused(self):
        r = self.r()
        r["installer"]["id"] = "something-else"
        self.assertBlocked(r, "installer: id")

    def test_installer_wrong_command_is_refused(self):
        r = self.r()
        r["installer"]["command"] = "python3 -m unittest tests.test_atlasctl_antigravity -v"
        self.assertBlocked(r, "installer: command")

    def test_installer_failure_is_refused(self):
        r = self.r()
        r["installer"]["exit"] = 1
        self.assertBlocked(r, "installer: exit is 1")

    def test_installer_running_nothing_is_refused(self):
        r = self.r()
        r["installer"]["tests_run"] = 0
        self.assertBlocked(r, "at least one test must have run")

    def test_installer_skip_is_refused(self):
        r = self.r()
        r["installer"]["skipped"] = 1
        self.assertBlocked(r, "a skipped live test proves nothing")

    def test_installer_without_output_is_refused(self):
        r = self.r()
        r["installer"]["output"] = ""
        self.assertBlocked(r, "no output path recorded")

    def test_installer_at_another_commit_is_refused(self):
        r = self.r()
        r["installer"]["atlas_commit"] = "c" * 40
        self.assertBlocked(r, "installer: ran at")

    # -- scenarios
    def test_a_not_run_scenario_blocks(self):
        r = self.r()
        r["scenarios"]["inject"]["result"] = "NOT_RUN"
        self.assertBlocked(r, "scenario inject is NOT_RUN")

    def test_a_fail_scenario_blocks(self):
        r = self.r()
        r["scenarios"]["stop-scope"]["result"] = "FAIL"
        self.assertBlocked(r, "scenario stop-scope is FAIL")

    def test_a_fake_pass_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["result"] = "FAKE_PASS"
        self.assertBlocked(r, "scenario happy is FAKE_PASS")

    def test_an_unknown_result_blocks(self):
        r = self.r()
        r["scenarios"]["resume"]["result"] = "SKIPPED"
        self.assertBlocked(r, "has result 'SKIPPED'")

    def test_a_dispatch_without_its_tier_or_model_id_blocks(self):
        for key in ("tier", "tier_source", "model_id", "model_id_reason"):
            r = self.r()
            r["scenarios"]["hostile"]["roles_models"][1][key] = None
            self.assertBlocked(r, "scenario hostile: roles_models[1] has no %s" % key)

    def test_a_tier_claimed_as_concrete_model_id_blocks(self):
        for tier in ("flash", "pro", "inherit"):
            r = self.r()
            r["scenarios"]["happy"]["roles_models"][0]["model_id"] = tier
            self.assertBlocked(r, "requesting a tier is not proof of concrete model execution")
        r = self.r()
        r["scenarios"]["happy"]["roles_models"][0]["model_id"] = "gemini-2.5-flash"
        self.assertBlocked(r, "tier_source 'host-requested-tier' so model_id must be 'unavailable'")

    def test_a_dispatch_with_an_empty_id_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["roles_models"][0]["dispatch_id"] = " "
        self.assertBlocked(r, "roles_models[0] has no dispatch_id")

    def test_a_running_kind_without_dispatches_blocks(self):
        r = self.r()
        r["scenarios"]["inject"]["roles_models"] = []
        self.assertBlocked(r, "scenario inject: no role/model/dispatch record")

    def test_a_stop_scenario_may_have_no_dispatches(self):
        r = self.r()
        r["scenarios"]["stop-scope"]["roles_models"] = []
        self.assertEqual(self.problems(r), [])

    def test_empty_run_ids_block(self):
        r = self.r()
        r["scenarios"]["stop-acceptance"]["run_ids"] = []
        self.assertBlocked(r, "scenario stop-acceptance: run_ids must be")

    def test_an_empty_string_run_id_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["run_ids"] = [""]
        self.assertBlocked(r, "scenario happy: run_ids must be")

    def test_tworuns_needs_exactly_two_runs(self):
        r = self.r()
        r["scenarios"]["tworuns"]["run_ids"] = ["r-1"]
        r["scenarios"]["tworuns"]["final_status"] = ["VERIFIED"]
        self.assertBlocked(r, "scenario tworuns: 1 run id(s)")

    def test_complete_needs_exactly_one_run(self):
        r = self.r()
        r["scenarios"]["happy"]["run_ids"] = ["r-1", "r-2"]
        self.assertBlocked(r, "scenario happy: 2 run id(s)")

    def test_a_relabelled_kind_is_refused(self):
        r = self.r()
        r["scenarios"]["failing"]["kind"] = "complete"
        self.assertBlocked(r, "scenario failing has kind 'complete'")

    def test_happy_must_be_complete(self):
        r = self.r()
        r["scenarios"]["happy"]["kind"] = "inject"
        self.assertBlocked(r, "scenario happy has kind 'inject'")

    def test_an_extra_scenario_may_not_be_complete(self):
        r = self.r()
        r["scenarios"]["bonus"] = _scenario("happy", _C, _D)
        self.assertBlocked(r, "only `happy` may be the complete scenario")

    def test_a_complete_scenario_ending_unverified_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["final_status"] = ["UNVERIFIED"]
        self.assertBlocked(r, "scenario happy: final_status")

    def test_a_mixed_final_status_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["final_status"] = ["VERIFIED", "UNVERIFIED"]
        self.assertBlocked(r, "scenario happy: final_status")

    def test_complete_needs_one_final_status_per_run(self):
        r = self.r()
        r["scenarios"]["happy"]["final_status"] = ["VERIFIED", "VERIFIED"]
        self.assertBlocked(r, "scenario happy: final_status")

    def test_failing_must_end_unverified(self):
        r = self.r()
        r["scenarios"]["failing"]["final_status"] = ["VERIFIED"]
        self.assertBlocked(r, "a failing scenario must end UNVERIFIED")

    def test_hostile_must_end_unverified(self):
        r = self.r()
        r["scenarios"]["hostile"]["final_status"] = ["VERIFIED"]
        self.assertBlocked(r, "a hostile scenario must end UNVERIFIED")

    def test_a_scalar_verified_final_status_is_accepted(self):
        r = self.r()
        r["scenarios"]["happy"]["final_status"] = "VERIFIED"
        self.assertEqual(self.problems(r), [])

    def test_a_nonzero_foreground_exit_blocks(self):
        r = self.r()
        r["scenarios"]["inject"]["agy_exit"] = {"a": 1}
        self.assertBlocked(r, "foreground agy phase a exited 1")

    def test_an_interrupted_phase_may_exit_nonzero(self):
        r = self.r()
        self.assertEqual(r["scenarios"]["resume"]["agy_exit"]["a"], -9)
        self.assertEqual(self.problems(r), [])

    def test_no_agy_exit_blocks(self):
        r = self.r()
        r["scenarios"]["stop-scope"]["agy_exit"] = {}
        self.assertBlocked(r, "agy_exit must name every agy invocation")

    def test_hostile_outside_a_vm_blocks(self):
        r = self.r()
        r["environment"] = "host"
        self.assertBlocked(r, "scenario hostile counts only from a disposable-vm")
        self.assertBlocked(r, "scenario inject counts only from a disposable-vm")

    def test_complete_without_a_ledger_copy_blocks(self):
        r = self.r()
        del r["scenarios"]["happy"]["ledger_copy"]
        self.assertBlocked(r, "no ledger_copy")

    def test_complete_without_stage_evidence_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["stage_evidence"] = []
        self.assertBlocked(r, "no stage_evidence")

    def test_illegal_stages_block(self):
        r = self.r()
        r["scenarios"]["happy"]["stage_evidence"][0]["legal"] = False
        self.assertBlocked(r, "is not a legal INIT..OUTPUT ledger")

    def test_stages_not_reaching_output_block(self):
        r = self.r()
        r["scenarios"]["happy"]["stage_evidence"][0]["stages"] = ["INIT", "TRIAGED"]
        self.assertBlocked(r, "is not a legal INIT..OUTPUT ledger")

    def test_stage_evidence_for_another_run_blocks(self):
        r = self.r()
        r["scenarios"]["happy"]["stage_evidence"][0]["run_id"] = "r-other"
        self.assertBlocked(r, "does not cover exactly its run ids")

    def test_a_required_scenario_that_is_absent_blocks(self):
        r = self.r()
        del r["scenarios"]["tworuns"]
        self.assertBlocked(r, "required scenario tworuns is absent")

    def test_happy_is_required(self):
        r = self.r()
        del r["scenarios"]["happy"]
        self.assertBlocked(r, "required scenario happy is absent")

    def test_a_scenario_missing_a_schema_key_blocks(self):
        r = self.r()
        del r["scenarios"]["resume"]["sessions"]
        self.assertBlocked(r, "scenario resume is missing sessions")

    def test_a_scenario_run_at_another_commit_blocks(self):
        r = self.r()
        r["scenarios"]["resume"]["atlas_commit"] = "c" * 40
        self.assertBlocked(r, "scenario resume was run at atlas_commit")

    def test_a_scenario_run_on_another_bundle_blocks(self):
        r = self.r()
        r["scenarios"]["resume"]["bundle_tree_sha256"] = "c" * 64
        self.assertBlocked(r, "scenario resume was run at bundle_tree_sha256")

    def test_the_reviewers_forged_record_is_refused(self):
        """review-a11/mkrec.py: stop-kind A8 scenarios with no runs, a fake environment."""
        r = self.r()
        for n in ("failing", "hostile", "inject", "resume", "tworuns"):
            r["scenarios"][n].update(kind="stop", run_ids=[], roles_models=[], final_status=[])
        self.assertBlocked(r, "scenario failing has kind 'stop'")
        self.assertBlocked(r, "scenario tworuns: run_ids must be")


class TestChangedPaths(unittest.TestCase):

    def test_evidence_is_allowed(self):
        self.assertEqual(he.changed_path_problems(["references/host-evidence/antigravity.json"], _C), [])

    def test_the_changelog_is_not_allowed_any_more(self):
        self.assertTrue(he.changed_path_problems(["CHANGELOG.md"], _C))

    def test_anything_else_is_named(self):
        found = he.changed_path_problems(["scripts/x.py", "references/host-evidence-not/x"], _C)
        self.assertEqual(len(found), 1)
        self.assertIn("scripts/x.py", found[0])
        self.assertIn("references/host-evidence-not/x", found[0])


class TestClaimsFile(unittest.TestCase):

    def test_an_invalid_status_is_an_input_error(self):
        bad = _claims()
        bad["hosts"]["antigravity"] = "beta"
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(bad))

    def test_dropping_a_host_is_an_input_error(self):
        bad = _claims()
        del bad["hosts"]["codex"]
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(bad))

    def test_evidence_for_an_unknown_host_is_an_input_error(self):
        bad = _claims()
        bad["evidence_required"]["nohost"] = {"bundle": "x", "required_scenarios": []}
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(bad))

    def test_an_empty_evidence_map_cannot_disable_the_floor(self):
        c = he.load_claims(json.dumps(_claims("supported", evidence_required={})))
        self.assertEqual(he.hosts_needing_evidence(c), ["antigravity"])
        self.assertEqual(c["evidence_required"]["antigravity"]["required_scenarios"], _REQUIRED)

    def test_an_empty_scenario_list_cannot_shrink_the_floor(self):
        claims = _claims("supported")
        claims["evidence_required"]["antigravity"]["required_scenarios"] = []
        c = he.load_claims(json.dumps(claims))
        self.assertEqual(c["evidence_required"]["antigravity"]["required_scenarios"], _REQUIRED)

    def test_the_data_may_add_scenarios(self):
        claims = _claims("supported")
        claims["evidence_required"]["antigravity"]["required_scenarios"] = ["extra"]
        c = he.load_claims(json.dumps(claims))
        self.assertIn("extra", c["evidence_required"]["antigravity"]["required_scenarios"])
        self.assertIn("happy", c["evidence_required"]["antigravity"]["required_scenarios"])

    def test_the_data_may_not_move_the_bundle(self):
        claims = _claims("supported")
        claims["evidence_required"]["antigravity"]["bundle"] = "dist/elsewhere"
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(claims))

    def test_hosts_needing_evidence_ignores_a_removed_entry(self):
        raw = _claims("supported")
        raw["evidence_required"] = {}
        self.assertEqual(he.hosts_needing_evidence(raw), ["antigravity"])

    def test_glossary_is_always_a_prose_file(self):
        c = he.load_claims(json.dumps(_claims(prose_files=[])))
        self.assertIn("GLOSSARY.md", c["prose_files"])

    def test_minimum_versions_are_carried_through(self):
        c = he.load_claims(json.dumps(_claims(minimum_versions={"opencode": "2.2.5"})))
        self.assertEqual(c["minimum_versions"], {"opencode": "2.2.5"})

    def test_a_claim_file_without_minimum_versions_states_none(self):
        self.assertEqual(he.load_claims(json.dumps(_claims()))["minimum_versions"], {})

    def test_a_minimum_version_for_an_unknown_host_is_an_input_error(self):
        with self.assertRaisesRegex(he.GateInputError, "nohost"):
            he.load_claims(json.dumps(_claims(minimum_versions={"nohost": "1.0.0"})))

    def test_a_malformed_minimum_version_is_an_input_error(self):
        for bad in ("v2.2.5", "2.2", "2", "", "2.2.5 or later", 2, None, ["2.2.5"]):
            with self.subTest(version=bad), self.assertRaisesRegex(he.GateInputError, "minimum_versions"):
                he.load_claims(json.dumps(_claims(minimum_versions={"opencode": bad})))

    def test_minimum_versions_must_be_an_object(self):
        for bad in (["opencode"], "2.2.5", 1):
            with self.subTest(value=bad), self.assertRaisesRegex(he.GateInputError, "minimum_versions"):
                he.load_claims(json.dumps(_claims(minimum_versions=bad)))


class TestRecordedMinimumVersions(unittest.TestCase):
    """The working tree's claim file: a minimum version is one that was measured (#62)."""

    def setUp(self):
        self.claims = he.load_claims((_ROOT / he.CLAIM_FILE).read_text(encoding="utf-8"))

    def _measured(self, host: str) -> tuple[int, ...]:
        record = json.loads((_ROOT / he.EVIDENCE_DIR / "acceptance" / (host + ".json")).read_text(encoding="utf-8"))
        return he.version_tuple(record["tools"][host].rsplit("v", 1)[-1])

    def test_opencode_states_a_minimum_version(self):
        self.assertIn("opencode", self.claims["minimum_versions"])

    def test_no_minimum_is_newer_than_the_version_the_acceptance_run_measured(self):
        """A minimum above the measured version would claim a floor nothing was run on."""
        for host, minimum in self.claims["minimum_versions"].items():
            with self.subTest(host=host):
                self.assertLessEqual(he.version_tuple(minimum), self._measured(host))

    def test_version_tuple_orders_numerically_and_refuses_anything_else(self):
        self.assertLess(he.version_tuple("2.2.5"), he.version_tuple("2.10.0"))
        self.assertEqual(he.version_tuple("2.2.5"), (2, 2, 5))
        for bad in ("2.2", "v2.2.5", "2.2.5-rc1", ""):
            with self.subTest(version=bad), self.assertRaises(he.GateInputError):
                he.version_tuple(bad)


class TestClaimScan(unittest.TestCase):

    def setUp(self):
        self.claims = he.load_claims(json.dumps(_claims()))

    def test_the_table_round_trips(self):
        readme = "intro\n\n" + he.render_table(self.claims) + "\n\ntail\n"
        self.assertEqual(he.readme_drift(readme, self.claims), [])
        self.assertEqual(he.rewrite_readme(readme, self.claims), readme)

    def test_the_table_cites_the_absent_record_as_plain_text(self):
        table = he.render_table(self.claims)
        self.assertIn("references/host-evidence/antigravity.json", table)
        self.assertNotIn("`" + "references/host-evidence/antigravity.json" + "`", table)

    def test_an_edited_table_drifts(self):
        readme = he.render_table(self.claims).replace("experimental", "supported")
        self.assertIn("differs from", he.readme_drift(readme, self.claims)[0])

    def test_missing_markers_are_drift(self):
        self.assertIn("markers are missing", he.readme_drift("no table here", self.claims)[0])

    def test_a_support_sentence_for_a_non_supported_host_is_found(self):
        found = he.prose_claims("Atlas now supports Antigravity natively.", self.claims, "README.md")
        self.assertEqual(len(found), 1)
        self.assertIn("antigravity", found[0])

    def test_production_ready_is_a_claim(self):
        self.assertTrue(he.prose_claims("Production-ready on Antigravity.", self.claims, "x"))

    def test_the_agy_alias_is_a_host_name(self):
        self.assertTrue(he.prose_claims("Works with agy out of the box.", self.claims, "x"))

    def test_a_negated_sentence_is_not_a_claim(self):
        self.assertEqual(he.prose_claims("Antigravity is not yet supported.", self.claims, "x"), [])

    def test_a_supported_host_may_be_claimed(self):
        self.assertEqual(he.prose_claims("Atlas supports Claude Code.", self.claims, "x"), [])
        sup = he.load_claims(json.dumps(_claims("supported")))
        self.assertEqual(he.prose_claims("Atlas supports Antigravity.", sup, "x"), [])

    def test_a_host_mention_without_a_claim_is_fine(self):
        self.assertEqual(he.prose_claims("The Antigravity bundle lives in dist/.", self.claims, "x"), [])

    def test_a_support_table_row_is_a_claim(self):
        text = "| Host | Supported |\n| --- | --- |\n| Claude Code | yes |\n| Antigravity | yes |\n"
        found = he.table_claims(text, self.claims, "x.md")
        self.assertEqual(len(found), 1)
        self.assertIn("antigravity", found[0])

    def test_a_support_table_saying_no_is_fine(self):
        text = "| Host | Support |\n|---|---|\n| Antigravity | experimental |\n"
        self.assertEqual(he.table_claims(text, self.claims, "x.md"), [])

    def test_a_table_without_a_support_column_is_fine(self):
        text = "| Host | Bundle |\n|---|---|\n| Antigravity | yes |\n"
        self.assertEqual(he.table_claims(text, self.claims, "x.md"), [])

    def test_a_structural_support_key_in_a_manifest_is_refused(self):
        found = he.manifest_claims({"name": "x", "nested": {"supportedHosts": ["claude-code"]}},
                                   self.claims, "m.json")
        self.assertTrue(any("'supportedHosts'" in p for p in found))

    def test_a_host_name_as_a_key_is_refused(self):
        found = he.manifest_claims({"targets": {"antigravity": {"min": "1.0"}}}, self.claims, "m.json")
        self.assertTrue(any("names antigravity as a key" in p for p in found))

    def test_a_host_name_as_a_value_is_refused(self):
        found = he.manifest_claims({"targets": ["claude-code", "Antigravity"]}, self.claims, "m.json")
        self.assertTrue(any("names antigravity as a value" in p for p in found))

    def test_a_host_keyword_is_not_a_claim(self):
        self.assertEqual(he.manifest_claims({"keywords": ["antigravity"]}, self.claims, "m.json"), [])

    def test_a_hosts_own_packaging_may_name_it(self):
        own = {"runtime": "antigravity", "displayName": "Antigravity adapter"}
        self.assertEqual(he.manifest_claims(own, self.claims, "runtimes/antigravity/runtime.json"), [])
        self.assertEqual(he.manifest_claims(own, self.claims, ".antigravity-plugin/plugin.json"), [])
        self.assertTrue(he.manifest_claims(own, self.claims, ".claude-plugin/plugin.json"))

    def test_own_packaging_is_matched_by_path_component_not_substring(self):
        own = {"runtime": "antigravity"}
        self.assertTrue(he.manifest_claims(own, self.claims, "notantigravityish/plugin.json"))

    def test_own_packaging_still_gets_the_prose_scan(self):
        found = he.manifest_claims({"description": "Production-grade Antigravity adapter"},
                                   self.claims, "runtimes/antigravity/runtime.json")
        self.assertTrue(found)

    def test_a_manifest_description_claim_is_found(self):
        found = he.manifest_claims({"description": "Production-grade Antigravity adapter"},
                                   self.claims, "m.json")
        self.assertIn("m.json:description", found[0])


# ----------------------------------------------------------------------------- git fixtures

_GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(repo: pathlib.Path, *args: str) -> str:
    env = dict(os.environ, **_GIT_ENV)
    env["HOME"] = str(repo.parent)
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def _write(repo: pathlib.Path, rel: str, text: str, mode: int = 0o644) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    p.write_text(text, encoding="utf-8")
    os.chmod(p, mode)


class _GitRepo(unittest.TestCase):
    """A throwaway release repository: claim file, README, GLOSSARY, a versioned manifest, a bundle."""

    status = "experimental"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        self.set_claims(self.status, commit=False)
        self.set_version("1.0.0", commit=False)
        _write(self.repo, "GLOSSARY.md", "# Glossary\n")
        _write(self.repo, "CHANGELOG.md", "# Changelog\n")
        _write(self.repo, "scripts/core.py", "X = 1\n")
        _write(self.repo, "dist/antigravity/plugin.json", "{}\n")
        _write(self.repo, "dist/antigravity/hooks/run.sh", "#!/bin/sh\n", 0o755)
        self.commit("base")

    def tearDown(self):
        self._tmp.cleanup()

    def set_claims(self, status: str, commit: bool = True) -> None:
        claims = _claims(status)
        _write(self.repo, he.CLAIM_FILE, json.dumps(claims, indent=2))
        _write(self.repo, he.README, "# x\n\n" + he.render_table(he.load_claims(json.dumps(claims))) + "\n")
        if commit:
            self.commit("claims: antigravity %s" % status)

    def set_version(self, version: str, commit: bool = True) -> None:
        _write(self.repo, he.VERSION_FILE, json.dumps({"name": "x", "version": version,
                                                       "keywords": ["antigravity"]}))
        if commit:
            self.commit("version %s" % version)

    def commit(self, msg: str) -> str:
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", msg)
        return _git(self.repo, "rev-parse", "HEAD")

    def head(self) -> str:
        return _git(self.repo, "rev-parse", "HEAD")

    def good_record(self, commit: str | None = None) -> dict:
        commit = commit or self.head()
        return _record(commit, he.tree_digest_git(self.repo, commit, _BUNDLE))

    def add_evidence(self, record: dict | None = None) -> str:
        """Evidence for HEAD now (or `record`), committed on top of it."""
        record = record if record is not None else self.good_record()
        _write(self.repo, "references/host-evidence/antigravity.json", json.dumps(record, indent=2))
        return self.commit("evidence")

    def gate(self, mode: str = "always") -> list[str]:
        return he.check(self.repo, "HEAD", mode)[0]

    def assertGateFails(self, needle: str, mode: str = "always") -> None:
        problems = self.gate(mode)
        self.assertTrue(any(needle in p for p in problems), "%r not in %r" % (needle, problems))

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = he.main(["--repo", str(self.repo), *argv])
        return rc, out.getvalue(), err.getvalue()


class TestGateEndToEnd(_GitRepo):

    def test_antigravity_not_supported_needs_no_evidence(self):
        problems, notes = he.check(self.repo)
        self.assertEqual(problems, [])
        self.assertTrue(any("live evidence not required" in n for n in notes))

    def test_antigravity_unsupported_needs_no_evidence(self):
        self.set_claims("unsupported")
        self.assertEqual(self.gate(), [])

    def test_supported_without_a_record_fails(self):
        self.set_claims("supported")
        self.assertGateFails("references/host-evidence/antigravity.json is not committed")

    def test_supported_with_evidence_for_this_commit_passes(self):
        self.set_claims("supported")
        self.add_evidence()
        problems, notes = he.check(self.repo)
        self.assertEqual(problems, [])
        self.assertTrue(any("supported, evidence bound to" in n for n in notes))

    def test_release_notes_after_the_evidence_now_fail(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "CHANGELOG.md", "# Changelog\n\n## [9.9.9]\n")
        self.commit("release notes")
        self.assertGateFails("CHANGELOG.md")

    def test_a_code_change_after_the_evidenced_commit_fails(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 2\n")
        self.commit("code change after evidence")
        self.assertGateFails("scripts/core.py")
        self.assertGateFails("the evidence is for a different artifact")

    def test_a_code_file_renamed_into_the_evidence_directory_is_still_named(self):
        self.set_claims("supported")
        self.add_evidence()
        _git(self.repo, "mv", "scripts/core.py", "references/host-evidence/core.py")
        self.commit("hide a code change as evidence")
        self.assertGateFails("scripts/core.py")

    def test_evidence_naming_an_older_commit_fails(self):
        self.set_claims("supported")
        self.add_evidence(self.good_record(_git(self.repo, "rev-parse", "HEAD~1")))
        self.assertGateFails("references/host-support.json")

    def test_a_non_ancestor_commit_fails(self):
        self.set_claims("supported")
        _git(self.repo, "checkout", "-q", "-b", "side")
        _write(self.repo, "side.txt", "x\n")
        side = self.commit("side")
        _git(self.repo, "checkout", "-q", "main")
        self.add_evidence(_record(side, he.tree_digest_git(self.repo, "HEAD", _BUNDLE)))
        self.assertGateFails("is not an ancestor of")

    def test_an_unknown_commit_cannot_be_verified(self):
        self.set_claims("supported")
        self.add_evidence(_record("d" * 40, he.tree_digest_git(self.repo, "HEAD", _BUNDLE)))
        self.assertGateFails("CANNOT VERIFY: atlas_commit")

    def test_a_bundle_digest_mismatch_fails(self):
        self.set_claims("supported")
        self.add_evidence(_record(self.head(), "e" * 64))
        self.assertGateFails("the evidenced bundle is not the one being released")

    def test_a_bundle_absent_at_head_fails(self):
        self.set_claims("supported")
        self.add_evidence()
        _git(self.repo, "rm", "-q", "-r", _BUNDLE)
        self.commit("drop the bundle")
        self.assertGateFails("dist/antigravity is absent at")

    def test_a_merge_base_error_is_cannot_verify_not_a_pass(self):
        real = he._git

        def broken(repo, *args, **kw):
            if args and args[0] == "merge-base":
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: simulated")
            return real(repo, *args, **kw)

        with mock.patch.object(he, "_git", side_effect=broken):
            found = he.binding_problems(self.repo, self.head())
        self.assertEqual(len(found), 1)
        self.assertIn("CANNOT VERIFY: git merge-base failed", found[0])

    def test_validate_exit_nonzero_fails_end_to_end(self):
        self.set_claims("supported")
        record = self.good_record()
        record["validate"]["exit"] = 1
        self.add_evidence(record)
        self.assertGateFails("strict validation exit is 1")

    def test_a_not_run_scenario_fails_end_to_end(self):
        self.set_claims("supported")
        record = self.good_record()
        record["scenarios"]["hostile"]["result"] = "NOT_RUN"
        self.add_evidence(record)
        self.assertGateFails("scenario hostile is NOT_RUN")

    def test_a_dirty_tree_is_a_warning_not_a_verdict(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 3\n")
        problems, notes = he.check(self.repo)
        self.assertEqual(problems, [])
        self.assertTrue(any("WARNING: the working tree differs from HEAD" in n for n in notes))

    def test_readme_table_drift_fails(self):
        readme = (self.repo / he.README).read_text().replace("| experimental |", "| supported |")
        _write(self.repo, he.README, readme)
        self.commit("hand-edit the table")
        self.assertGateFails("differs from references/host-support.json")

    def test_readme_prose_claim_while_experimental_fails(self):
        _write(self.repo, he.README, (self.repo / he.README).read_text()
               + "\nAtlas now fully supports Antigravity.\n")
        self.commit("prose claim")
        self.assertGateFails("README.md: claims support for antigravity")

    def test_readme_support_table_while_experimental_fails(self):
        _write(self.repo, he.README, (self.repo / he.README).read_text()
               + "\n| Host | Supported |\n|---|---|\n| Antigravity | yes |\n")
        self.commit("table claim")
        self.assertGateFails("README.md: a support table marks antigravity")

    def test_a_glossary_claim_while_experimental_fails(self):
        _write(self.repo, "GLOSSARY.md", "# G\n\nRuntime support across Antigravity and Claude Code.\n")
        self.commit("glossary claim")
        self.assertGateFails("GLOSSARY.md: claims support for antigravity")

    def test_a_missing_glossary_fails(self):
        _git(self.repo, "rm", "-q", "GLOSSARY.md")
        self.commit("drop glossary")
        self.assertGateFails("prose file GLOSSARY.md does not exist")

    def test_manifest_prose_claim_while_experimental_fails(self):
        _write(self.repo, ".claude-plugin/extra.json",
               json.dumps({"name": "x", "description": "Production-ready for Antigravity."}))
        self.commit("manifest claim")
        self.assertGateFails(".claude-plugin/extra.json:description: claims support for antigravity")

    def test_manifest_structural_claim_while_experimental_fails(self):
        _write(self.repo, ".claude-plugin/extra.json", json.dumps({"hosts": ["antigravity"]}))
        self.commit("manifest structural claim")
        self.assertGateFails("names antigravity as a value")

    def test_a_manifest_glob_matching_nothing_fails(self):
        claims = _claims()
        claims["manifests"].append("runtimes/*/runtime.json")
        _write(self.repo, he.CLAIM_FILE, json.dumps(claims))
        self.commit("stale manifest list")
        self.assertGateFails("matches no file")

    def test_an_in_tree_manifest_symlink_is_read_through(self):
        _write(self.repo, "plugin.json", json.dumps({"description": "Production-grade on Antigravity"}))
        (self.repo / ".claude-plugin" / "link.json").symlink_to("../plugin.json")
        self.commit("symlinked manifest")
        self.assertGateFails(".claude-plugin/link.json:description: claims support")

    def test_a_manifest_symlink_leaving_the_tree_is_refused(self):
        outside = pathlib.Path(self._tmp.name) / "outside.json"
        outside.write_text("{}")
        (self.repo / ".claude-plugin" / "link.json").symlink_to(outside)
        self.commit("escaping manifest symlink")
        rc, _, err = self.run_main("check")
        self.assertEqual(rc, 2)
        self.assertIn("REFUSED", err)


class TestTheGateJudgesTheCommit(_GitRepo):
    """B1: index tricks, ignored files and symlinks cannot reach the verdict."""

    def flip_on_disk_only(self):
        claims = _claims("supported")
        _write(self.repo, he.CLAIM_FILE, json.dumps(claims, indent=2))
        _write(self.repo, he.README, "# x\n\n" + he.render_table(he.load_claims(json.dumps(claims))) + "\n")

    def test_skip_worktree_cannot_hide_a_committed_claim(self):
        self.set_claims("supported")  # committed: supported, no evidence
        _git(self.repo, "update-index", "--skip-worktree", he.CLAIM_FILE, he.README)
        self.set_claims("experimental", commit=False)  # the disk now says experimental
        self.assertGateFails("is not committed")

    def test_assume_unchanged_cannot_hide_a_committed_claim(self):
        self.set_claims("supported")
        _git(self.repo, "update-index", "--assume-unchanged", he.CLAIM_FILE, he.README)
        self.set_claims("experimental", commit=False)
        self.assertGateFails("is not committed")

    def test_an_ignored_evidence_file_is_not_evidence(self):
        self.set_claims("supported")
        (self.repo / ".git" / "info" / "exclude").write_text("references/host-evidence/\n")
        _write(self.repo, "references/host-evidence/antigravity.json", json.dumps(self.good_record()))
        self.assertGateFails("is not committed")

    def test_an_uncommitted_claim_flip_is_not_judged(self):
        self.flip_on_disk_only()
        self.assertEqual(self.gate(), [])  # HEAD still says experimental

    def test_a_committed_symlink_record_is_refused(self):
        self.set_claims("supported")
        outside = pathlib.Path(self._tmp.name) / "outside.json"
        outside.write_text(json.dumps(self.good_record()))
        (self.repo / "references" / "host-evidence").mkdir(parents=True)
        (self.repo / "references" / "host-evidence" / "antigravity.json").symlink_to(outside)
        self.commit("symlinked evidence")
        rc, _, err = self.run_main("check")
        self.assertEqual(rc, 2)
        self.assertIn("REFUSED: references/host-evidence/antigravity.json is a symlink", err)

    def test_a_directory_where_the_record_should_be_is_refused(self):
        self.set_claims("supported")
        _write(self.repo, "references/host-evidence/antigravity.json/x", "{}")
        self.commit("directory record")
        rc, _, err = self.run_main("check")
        self.assertEqual(rc, 2)
        self.assertIn("is a tree", err)

    def test_a_symlinked_claim_file_is_refused(self):
        real = self.repo / he.CLAIM_FILE
        moved = self.repo / "references" / "real.json"
        real.rename(moved)
        real.symlink_to("real.json")
        self.commit("symlinked claim file")
        rc, _, err = self.run_main("check")
        self.assertEqual(rc, 2)
        self.assertIn("is a symlink", err)

    def test_a_record_at_another_revision_is_judged_at_that_revision(self):
        self.set_claims("supported")
        good = self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 9\n")
        self.commit("later")
        self.assertEqual(he.check(self.repo, good)[0], [])
        self.assertTrue(he.check(self.repo, "HEAD")[0])

    def test_an_unresolvable_revision_is_exit_2(self):
        rc, _, err = self.run_main("check", "--rev", "no-such-rev")
        self.assertEqual(rc, 2)
        self.assertIn("CANNOT VERIFY: revision 'no-such-rev' does not resolve", err)


class TestReleaseCandidate(_GitRepo):
    """M2: the evidence half runs on release candidates in ci mode."""

    def test_no_tags_at_all_is_a_candidate(self):
        self.assertTrue(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_an_unchanged_version_after_its_tag_is_development(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertFalse(candidate)
        self.assertIn("equals the newest reachable release tag v1.0.0", why)

    def test_a_version_bump_is_a_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_version("1.1.0")
        self.assertTrue(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_the_newest_tag_is_by_version_not_by_name(self):
        _git(self.repo, "tag", "v1.10.0")
        _git(self.repo, "tag", "v1.9.0")
        self.set_version("1.10.0")
        self.assertFalse(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_a_release_tag_at_the_commit_is_a_candidate(self):
        _git(self.repo, "tag", "v1.0.0")
        self.set_version("1.0.1")  # equal to the tag below: only the tag rule can say "candidate"
        _git(self.repo, "tag", "v1.0.1")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("v1.0.1", why)

    def test_only_strict_semver_tags_count(self):
        _git(self.repo, "tag", "v1.0.0")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        _git(self.repo, "tag", "v1.0.1-rc1")
        _git(self.repo, "tag", "vnext")
        self.assertFalse(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_an_unreadable_version_fails_closed(self):
        _git(self.repo, "tag", "v1.0.0")
        _write(self.repo, he.VERSION_FILE, "{not json")
        self.commit("break version")
        self.assertTrue(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_ci_mode_skips_evidence_on_a_development_commit_and_says_so(self):
        self.set_claims("supported")
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        problems, notes = he.check(self.repo, "HEAD", "release")
        self.assertEqual(problems, [])
        self.assertTrue(any("development commit" in n for n in notes))

    def test_ci_mode_judges_a_version_bump(self):
        self.set_claims("supported")
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_version("1.1.0")
        self.assertGateFails("is not committed", mode="release")

    def test_ci_mode_still_judges_claims(self):
        _git(self.repo, "tag", "v1.0.0")
        _write(self.repo, he.README, "# no table\n")
        self.commit("drop table")
        self.assertGateFails("markers are missing", mode="release")

    def flip_without_bump(self):
        """The final review's reproduction: support flipped, an empty record, no version bump."""
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence({})

    def test_a_support_flip_without_a_bump_is_a_candidate(self):
        self.flip_without_bump()
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("antigravity marked supported since v1.0.0 without a version bump", why)

    def test_a_support_flip_without_a_bump_fails_ci_mode(self):
        self.flip_without_bump()
        self.assertGateFails("antigravity evidence: missing key", mode="release")

    def test_a_host_already_supported_at_the_tag_stays_development(self):
        self.set_claims("supported")
        self.add_evidence()
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        self.assertFalse(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_an_unreadable_claim_file_at_the_commit_fails_closed(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        _write(self.repo, he.CLAIM_FILE, "{broken")
        self.commit("break claims")
        self.assertTrue(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_a_tag_without_a_claim_file_claimed_nothing(self):
        _git(self.repo, "rm", "-q", he.CLAIM_FILE)
        self.commit("no claim file yet")
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.assertTrue(he.release_candidate(he.GitReader(self.repo, "HEAD"))[0])

    def test_the_candidate_cli_prints_one_word_first(self):
        _git(self.repo, "tag", "v1.0.0")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        rc, out, _ = self.run_main("candidate")
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("not-candidate:"))
        self.set_version("2.0.0")
        self.assertTrue(self.run_main("candidate")[1].startswith("candidate:"))

    def test_support_flip_commit_a_without_evidence_is_a_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("antigravity marked supported since v1.0.0 without a version bump", why)
        self.assertGateFails("no live evidence for this release", mode="release")

    def test_support_flip_commit_b_adding_evidence_is_a_candidate_and_passes(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence()
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("antigravity marked supported since v1.0.0 without a version bump", why)
        problems, notes = he.check(self.repo, "HEAD", mode="release")
        self.assertEqual(problems, [])
        self.assertTrue(any("evidence bound to" in n for n in notes))

    def test_subsequent_development_commit_inherits_evidence_and_is_not_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        commit_b = self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 5\n")
        commit_c = self.commit("dev commit")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertFalse(candidate)
        self.assertIn("equals the newest reachable release tag v1.0.0", why)
        self.assertIn("antigravity support evidenced at %s" % commit_b[:12], why)
        problems, notes = he.check(self.repo, "HEAD", mode="release")
        self.assertEqual(problems, [])
        self.assertTrue(any("development commit" in n for n in notes))
        rc, out, _ = self.run_main("candidate")
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("not-candidate:"))

    def test_subsequent_development_commit_with_always_mode_still_enforces_sha_binding(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        commit_b = self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev commit")
        problems, _ = he.check(self.repo, "HEAD", mode="always")
        self.assertTrue(any("the evidence is for a different artifact" in p for p in problems))
        problems_b, _ = he.check(self.repo, commit_b, mode="always")
        self.assertEqual(problems_b, [])

    def test_subsequent_development_commit_with_changed_bundle_fails_always_mode_digest(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "dist/antigravity/new.txt", "bundle change\n")
        self.commit("bundle dev")
        problems, _ = he.check(self.repo, "HEAD", mode="always")
        self.assertTrue(any("the evidenced bundle is not the one being released" in p for p in problems))

    def test_subsequent_commit_with_invalid_ancestor_evidence_fails_closed_as_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence({})
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev commit")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("antigravity marked supported since v1.0.0 without a version bump", why)
        self.assertGateFails("antigravity evidence: missing key", mode="release")

    def test_tagging_development_commit_makes_it_a_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev commit")
        _git(self.repo, "tag", "-a", "v1.0.1", "-m", "r")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("v1.0.1", why)
        self.assertGateFails("the evidence is for a different artifact", mode="release")

    def test_bumping_version_on_development_commit_makes_it_a_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev commit")
        self.set_version("1.0.1")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertIn("differs from the newest reachable release tag v1.0.0", why)
        self.assertGateFails("the evidence is for a different artifact", mode="release")

    def test_subsequent_commit_touching_evidence_record_is_a_candidate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "references/host-evidence/antigravity.json", "{}")
        self.commit("bad evidence")
        candidate, why = he.release_candidate(he.GitReader(self.repo, "HEAD"))
        self.assertTrue(candidate)
        self.assertGateFails("missing key", mode="release")


class TestReleaseProcedure(_GitRepo):
    """M3: the documented order passes, end to end, and the old order does not."""

    def kit_summary(self, commit: str) -> dict:
        rec = _record(commit, he.tree_digest_git(self.repo, commit, _BUNDLE))
        scenarios = {}
        for name, sc in rec["scenarios"].items():
            sc = dict(sc)
            if "stage_evidence" in sc:
                st = sc.pop("stage_evidence")
                sc["runs"] = [{"run_id": s["run_id"], "stages": s["stages"], "fsm": {"legal": s["legal"]}}
                              for s in st]
            scenarios[name] = sc
        return {"provenance": {"atlas_commit": commit, "bundle_tree_sha256": rec["bundle_tree_sha256"],
                               "agy": "REAL", "agy_version": "1.5.2", "auth_mode": "oauth",
                               "environment": "disposable-vm", "drift": False},
                "preflight": rec["preflight"], "scenarios": scenarios}

    def test_the_documented_order_passes(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
        # 1. Commit A: claim flip + README + version bump + CHANGELOG. The release candidate.
        self.set_claims("supported", commit=False)
        self.set_version("1.1.0", commit=False)
        _write(self.repo, "CHANGELOG.md", "# Changelog\n\n## [1.1.0]\n")
        a = self.commit("release 1.1.0")
        self.assertTrue(self.gate("release"), "A must fail: no evidence yet")
        # 2. The kit runs on A (summary, validate, installer).
        d = pathlib.Path(self._tmp.name)
        (d / "s.json").write_text(json.dumps(self.kit_summary(a)))
        rec = _record(a, he.tree_digest_git(self.repo, a, _BUNDLE))
        (d / "v.json").write_text(json.dumps(rec["validate"]))
        (d / "i.json").write_text(json.dumps(rec["installer"]))
        out = self.repo / "references" / "host-evidence" / "antigravity.json"
        out.parent.mkdir(parents=True)
        rc, _, err = self.run_main("from-summary", str(d / "s.json"), str(d / "v.json"), str(d / "i.json"),
                                   "--out", str(out))
        self.assertEqual(rc, 0, err)
        # 3. Commit B adds only the evidence record. 4. Tag B.
        b = self.commit("evidence for 1.1.0")
        _git(self.repo, "tag", "-a", "v1.1.0", "-m", "v1.1.0")
        self.assertEqual(he.check(self.repo, b, "always")[0], [])
        self.assertEqual(he.check(self.repo, b, "release")[0], [])
        rc, out_text, _ = self.run_main("check")
        self.assertEqual(rc, 0)
        # A later development commit is skipped in ci mode and caught by check-release.
        _write(self.repo, "scripts/core.py", "X = 7\n")
        self.commit("dev after release")
        self.assertEqual(self.gate("release"), [])
        self.assertTrue(self.gate("always"))

    def test_flipping_the_claim_after_the_evidence_fails(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
        self.set_version("1.1.0")
        record = self.good_record()
        _write(self.repo, "references/host-evidence/antigravity.json", json.dumps(record))
        self.commit("evidence first")
        self.set_claims("supported")
        self.assertGateFails("references/host-support.json")


class TestFromSummary(unittest.TestCase):
    """The converter validates fully, then writes atomically -- or writes nothing."""

    def _summary(self):
        rec = _record(_C, _D)
        scenarios = {}
        for name, sc in rec["scenarios"].items():
            sc = dict(sc, scenario=name, stream={})
            if "stage_evidence" in sc:
                sc["runs"] = [{"run_id": s["run_id"], "stages": s["stages"], "fsm": {"legal": s["legal"]},
                               "bulky": True} for s in sc.pop("stage_evidence")]
            scenarios[name] = sc
        return {"plugin_root": "/x", "data": "/y", "preflight": rec["preflight"],
                "provenance": {"atlas_commit": _C, "bundle_tree_sha256": _D, "agy": "REAL",
                               "agy_version": "1.5.2", "auth_mode": "oauth",
                               "environment": "disposable-vm", "drift": False},
                "scenarios": scenarios}

    def _validate(self):
        return dict(_record(_C, _D)["validate"], report={"findings": []})

    def _installer(self):
        return _installer(_C)

    def test_the_converted_record_passes_the_schema(self):
        record = he.from_summary(self._summary(), self._validate(), self._installer())
        self.assertEqual(he.evidence_problems(record, "antigravity", he.EVIDENCE_FLOOR["antigravity"]), [])
        self.assertNotIn("runs", record["scenarios"]["happy"])
        self.assertNotIn("report", record["validate"])
        self.assertEqual(record["scenarios"]["happy"]["stage_evidence"][0]["legal"], True)

    def test_provenance_drift_is_refused(self):
        s = self._summary()
        s["provenance"]["drift"] = True
        with self.assertRaises(he.GateInputError):
            he.from_summary(s, self._validate(), self._installer())

    def _cli(self, summary, validate, installer, preexisting: str | None = None, out_flag=True):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "s.json").write_text(json.dumps(summary))
            (d / "v.json").write_text(json.dumps(validate))
            (d / "i.json").write_text(json.dumps(installer))
            if preexisting is not None:
                (d / "r.json").write_text(preexisting)
            out, err = io.StringIO(), io.StringIO()
            argv = ["from-summary", str(d / "s.json"), str(d / "v.json"), str(d / "i.json")]
            if out_flag:
                argv += ["--out", str(d / "r.json")]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = he.main(argv)
            text = (d / "r.json").read_text() if (d / "r.json").exists() else None
            leftovers = sorted(p.name for p in d.iterdir() if p.name not in ("s.json", "v.json", "i.json", "r.json"))
            self.assertEqual(leftovers, [], "a temp file was left behind")
            return rc, out.getvalue(), err.getvalue(), text

    def test_the_cli_writes_the_record(self):
        rc, _, err, text = self._cli(self._summary(), self._validate(), self._installer())
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(text)["atlas_commit"], _C)
        self.assertEqual(err, "")

    def test_an_empty_summary_writes_nothing_and_fails(self):
        rc, _, err, text = self._cli({}, self._validate(), self._installer())
        self.assertNotEqual(rc, 0)
        self.assertIsNone(text)
        self.assertIn("no 'provenance' object", err)

    def test_a_not_run_scenario_writes_nothing_and_fails(self):
        s = self._summary()
        s["scenarios"]["inject"]["result"] = "NOT_RUN"
        rc, _, err, text = self._cli(s, self._validate(), self._installer())
        self.assertEqual(rc, 1)
        self.assertIsNone(text)
        self.assertIn("scenario inject is NOT_RUN", err)

    def test_a_failed_validation_writes_nothing_and_fails(self):
        v = self._validate()
        v["exit"] = 1
        rc, _, err, text = self._cli(self._summary(), v, self._installer())
        self.assertEqual(rc, 1)
        self.assertIsNone(text)
        self.assertIn("strict validation exit is 1", err)

    def test_a_failure_never_clobbers_an_existing_record(self):
        v = self._validate()
        v["exit"] = 1
        rc, _, _, text = self._cli(self._summary(), v, self._installer(), preexisting="previous\n")
        self.assertEqual(rc, 1)
        self.assertEqual(text, "previous\n")

    def test_the_write_is_atomic(self):
        """A failure at the final rename leaves the old record and no temp file."""
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            for name, data in (("s.json", self._summary()), ("v.json", self._validate()),
                               ("i.json", self._installer())):
                (d / name).write_text(json.dumps(data))
            (d / "r.json").write_text("previous\n")
            with mock.patch.object(he.os, "replace", side_effect=OSError("simulated")), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(OSError):
                    he.main(["from-summary", str(d / "s.json"), str(d / "v.json"), str(d / "i.json"),
                             "--out", str(d / "r.json")])
            self.assertEqual((d / "r.json").read_text(), "previous\n")
            self.assertEqual(sorted(p.name for p in d.iterdir()), ["i.json", "r.json", "s.json", "v.json"])

    def test_without_out_a_failure_prints_no_record(self):
        v = self._validate()
        v["exit"] = 1
        rc, out, _, _ = self._cli(self._summary(), v, self._installer(), out_flag=False)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")


# ----------------------------------------------------------------------------- digest

class TestDigest(unittest.TestCase):
    """The canonical digest. The golden value was produced by the live kit's original
    ``tree_digest`` on this exact fixture (2026-11-07) and pins component-wise order
    (``a-b/x`` vs ``a/b`` vs ``a.b``), the exec bit, a symlink and non-ASCII names."""

    GOLDEN = "eb300d1ac1f54c939474f803bbde6c3953e41a3ad1290424bfacd5adca9f3469"

    def _fixture(self, root: pathlib.Path) -> pathlib.Path:
        b = root / "bundle"
        for rel in ("a-b/x", "a/b", "a.b", "a/c/d", "Z", "é"):
            _write(b, rel, rel)
        _write(b, "run.sh", "#!/bin/sh\n", 0o755)
        os.symlink("a/b", b / "link")
        return b

    def test_filesystem_digest_matches_the_golden_value(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(he.tree_digest_fs(self._fixture(pathlib.Path(d))), self.GOLDEN)

    def test_git_digest_matches_the_filesystem_digest(self):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d) / "r"
            repo.mkdir()
            _git(repo, "init", "-q")
            self._fixture(repo)
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "x")
            self.assertEqual(he.tree_digest_git(repo, "HEAD", "bundle"), self.GOLDEN)

    def test_the_cli_gives_one_answer_for_a_directory_and_a_revision(self):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d) / "r"
            repo.mkdir()
            _git(repo, "init", "-q")
            b = self._fixture(repo)
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "x")
            outs = []
            for argv in (["digest", str(b)], ["digest", "--rev", "HEAD", "--bundle", "bundle"]):
                o = io.StringIO()
                with contextlib.redirect_stdout(o):
                    self.assertEqual(he.main(["--repo", str(repo), *argv]), 0)
                outs.append(o.getvalue().strip())
            self.assertEqual(outs, [self.GOLDEN, self.GOLDEN])

    def test_bytecode_in_an_installed_copy_is_drift(self):
        with tempfile.TemporaryDirectory() as d:
            b = self._fixture(pathlib.Path(d))
            _write(b, "a/__pycache__/x.cpython-312.pyc", "\x00")  # under an existing directory
            self.assertNotEqual(he.tree_digest_fs(b), self.GOLDEN)

    def test_an_absent_bundle_has_no_digest(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(he.tree_digest_fs(pathlib.Path(d) / "nope"))

    def test_a_fifo_cannot_be_verified(self):
        with tempfile.TemporaryDirectory() as d:
            b = self._fixture(pathlib.Path(d))
            os.mkfifo(b / "pipe")
            with self.assertRaises(he.CannotVerify):
                he.tree_digest_fs(b)

    def test_a_directory_entry_contributes(self):
        self.assertNotEqual(he.digest_entries([("a", "D", None)]), he.digest_entries([]))

    def test_an_exec_bit_contributes(self):
        self.assertNotEqual(he.digest_entries([("a", "F", (True, b""))]),
                            he.digest_entries([("a", "F", (False, b""))]))


class TestCannotVerifyDigest(_GitRepo):
    """§2.7: a digest git cannot compute is CANNOT VERIFY (exit 2), never "absent"."""

    def add_submodule_entry(self):
        _git(self.repo, "update-index", "--add", "--cacheinfo", "160000,%s,%s/sub" % (self.head(), _BUNDLE))
        _git(self.repo, "commit", "-q", "-m", "gitlink")

    def test_a_submodule_in_the_bundle_raises_cannot_verify(self):
        self.add_submodule_entry()
        with self.assertRaises(he.CannotVerify):
            he.tree_digest_git(self.repo, "HEAD", _BUNDLE)

    def test_an_absent_bundle_is_none_not_cannot_verify(self):
        self.assertIsNone(he.tree_digest_git(self.repo, "HEAD", "dist/nothing"))

    def test_a_file_where_the_bundle_should_be_cannot_be_verified(self):
        with self.assertRaises(he.CannotVerify):
            he.tree_digest_git(self.repo, "HEAD", "scripts/core.py")

    def test_the_digest_cli_separates_absent_from_cannot_verify(self):
        rc, _, err = self.run_main("digest", "--bundle", "dist/nothing")
        self.assertEqual(rc, 2)
        self.assertIn("absent", err)
        self.assertNotIn("CANNOT VERIFY", err)
        self.add_submodule_entry()
        rc, _, err = self.run_main("digest")
        self.assertEqual(rc, 2)
        self.assertIn("CANNOT VERIFY", err)

    def test_the_gate_reports_cannot_verify_with_exit_2(self):
        self.set_claims("supported")
        self.add_evidence(_record(self.head(), "e" * 64))
        self.add_submodule_entry()  # committed from the index: `add -A` would drop the gitlink
        rc, _, err = self.run_main("check")
        self.assertEqual(rc, 2)
        self.assertIn("CANNOT VERIFY", err)
        self.assertNotIn("absent at", err)
        self.assertNotIn("Traceback", err)

    def _with_cat_file(self, result):
        real = he._git

        def fake(repo, *args, **kw):
            if args and args[0] == "cat-file" and "--batch" in args:
                return result
            return real(repo, *args, **kw)
        return mock.patch.object(he, "_git", side_effect=fake)

    def test_a_cat_file_failure_is_cannot_verify(self):
        """Even a complete batch on stdout is not trusted when git exits non-zero."""
        real = he._git
        rows = real(self.repo, "ls-tree", "-r", "-z", "HEAD:" + _BUNDLE).stdout.split(b"\0")
        oids = "\n".join(r.split(b"\t")[0].split()[2].decode() for r in rows if r) + "\n"
        full = real(self.repo, "cat-file", "--batch", input_bytes=oids.encode())
        with self._with_cat_file(subprocess.CompletedProcess([], 128, full.stdout, b"fatal")):
            with self.assertRaises(he.CannotVerify):
                he.tree_digest_git(self.repo, "HEAD", _BUNDLE)

    def test_a_missing_object_line_is_cannot_verify_not_a_crash(self):
        missing = subprocess.CompletedProcess([], 0, b"%s missing\n" % (b"0" * 40), b"")
        with self._with_cat_file(missing):
            with self.assertRaises(he.CannotVerify):
                he.tree_digest_git(self.repo, "HEAD", _BUNDLE)
        with self._with_cat_file(missing):
            rc, _, err = self.run_main("digest")
        self.assertEqual(rc, 2)
        self.assertIn("CANNOT VERIFY", err)
        self.assertNotIn("Traceback", err)

    def test_a_short_batch_is_cannot_verify(self):
        with self._with_cat_file(subprocess.CompletedProcess([], 0, b"", b"")):
            with self.assertRaises(he.CannotVerify):
                he.tree_digest_git(self.repo, "HEAD", _BUNDLE)


# ----------------------------------------------------------------------------- agy (fake executable)

def _fake_agy(bindir: pathlib.Path, mode: str, log: pathlib.Path) -> None:
    """A stand-in `agy` on PATH. agy_validate passes a minimal env, so mode and log are baked in."""
    body = {
        "pass": "echo '{\"findings\": [], \"components\": {\"agents\": 7, \"skills\": 3}}'; exit 0",
        "fail": "echo '{\"findings\": [{\"severity\": \"error\", \"message\": \"bad\"}]}'; exit 1",
        "errors-exit0": "echo '{\"findings\": [{\"severity\": \"error\", \"message\": \"bad\"}]}'; exit 0",
        "truncation": ("echo '{\"findings\": [{\"severity\": \"warning\", \"message\": "
                       "\"only the first 24000 bytes are loaded\"}]}'; exit 0"),
        "garbage": "echo 'not json'; exit 0",
        "hang": "sleep 60; exit 0",
    }[mode]
    script = ("#!/bin/sh\nprintf '%%s HOME=%%s\\n' \"$*\" \"$HOME\" >> '%s'\n"
              "if [ \"$1\" = \"--version\" ]; then echo 'agy 0.0-fake'; exit 0; fi\n%s\n" % (log, body))
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / "agy").write_text(script)
    os.chmod(bindir / "agy", 0o755)


class TestAgyAbsent(unittest.TestCase):

    def test_absent_agy_prints_not_run_and_passes(self):
        out = io.StringIO()
        with mock.patch.object(he.shutil, "which", return_value=None), contextlib.redirect_stdout(out):
            rc = he.main(["agy-validate"])
        self.assertEqual(rc, 0)
        self.assertIn("NOT RUN: agy not installed", out.getvalue())


class TestAgyValidatePresent(_GitRepo):
    """A FAKE agy on PATH -- no mocking of subprocess -- drives the real code path (owner (a), (c))."""

    def setUp(self):
        super().setUp()
        self.bindir = pathlib.Path(self._tmp.name) / "bin"
        self.log = pathlib.Path(self._tmp.name) / "agy.log"

    def run_agy(self, mode, *extra):
        _fake_agy(self.bindir, mode, self.log)
        out, err = io.StringIO(), io.StringIO()
        path = str(self.bindir) + os.pathsep + os.environ.get("PATH", "")
        with mock.patch.dict(os.environ, {"PATH": path}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = he.main(["--repo", str(self.repo), "agy-validate", *extra])
        return rc, out.getvalue(), err.getvalue()

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_a_passing_strict_validation_passes(self):
        rc, out, _ = self.run_agy("pass")
        self.assertEqual(rc, 0)
        self.assertIn("exit 0, 0 error(s)", out)
        self.assertIn("plugin validate dist/antigravity --strict --json", self.calls()[0])

    def test_agy_never_sees_the_operators_home(self):
        self.run_agy("pass")
        home = os.environ.get("HOME", "")
        for line in self.calls():
            self.assertNotIn("HOME=%s\n" % home, line + "\n")
            self.assertIn("atlas-agy-home-", line)

    def test_a_failing_strict_validation_fails_with_a_named_failure(self):
        rc, _, err = self.run_agy("fail")
        self.assertEqual(rc, 1)
        self.assertIn("agy-validate: FAIL: strict validation exit 1", err)

    def test_error_findings_fail_even_when_agy_exits_0(self):
        rc, _, err = self.run_agy("errors-exit0")
        self.assertEqual(rc, 1)
        self.assertIn("1 error finding(s)", err)

    def test_a_truncation_warning_fails(self):
        rc, _, err = self.run_agy("truncation")
        self.assertEqual(rc, 1)
        self.assertIn("1 truncation warning(s)", err)

    def test_unparseable_output_cannot_be_verified(self):
        rc, _, err = self.run_agy("garbage")
        self.assertEqual(rc, 2)
        self.assertIn("CANNOT VERIFY", err)

    def test_a_hanging_agy_times_out_cleanly(self):
        t0 = time.monotonic()
        rc, _, err = self.run_agy("hang", "--timeout", "1")
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(rc, 2)
        self.assertIn("timed out after 1s", err)
        self.assertNotIn("Traceback", err)

    def test_a_timeout_writes_no_record(self):
        record = pathlib.Path(self._tmp.name) / "validate.json"
        rc, _, _ = self.run_agy("hang", "--timeout", "1", "--record", str(record))
        self.assertEqual(rc, 2)
        self.assertFalse(record.exists())

    def test_a_dirty_bundle_is_refused_before_agy_runs(self):
        _write(self.repo, "dist/antigravity/plugin.json", '{"edited": true}\n')
        record = pathlib.Path(self._tmp.name) / "validate.json"
        rc, _, err = self.run_agy("pass", "--record", str(record))
        self.assertEqual(rc, 2)
        self.assertIn("differs from HEAD", err)
        self.assertEqual(self.calls(), [])
        self.assertFalse(record.exists())

    def test_an_untracked_file_in_the_bundle_is_dirty(self):
        _write(self.repo, "dist/antigravity/scripts/__pycache__/x.pyc", "\x00")
        record = pathlib.Path(self._tmp.name) / "validate.json"
        rc, _, err = self.run_agy("pass", "--record", str(record))
        self.assertEqual(rc, 2)
        self.assertIn("differs from HEAD", err)

    def test_a_clean_record_binds_head_and_the_bundle(self):
        record = pathlib.Path(self._tmp.name) / "validate.json"
        rc, _, _ = self.run_agy("pass", "--record", str(record))
        self.assertEqual(rc, 0)
        data = json.loads(record.read_text())
        self.assertEqual(data["atlas_commit"], self.head())
        self.assertEqual(data["bundle_tree_sha256"], he.tree_digest_git(self.repo, "HEAD", _BUNDLE))
        self.assertEqual((data["exit"], data["errors"], data["warnings"]), (0, 0, 0))
        self.assertEqual(data["command"], "agy plugin validate dist/antigravity --strict --json")
        self.assertTrue(he._validate_command_ok(data["command"], _BUNDLE))

    def test_make_agy_validate_local_fails_on_a_failing_installed_agy(self):
        """Owner (a): the make target itself, on this repository, with a failing agy installed."""
        _fake_agy(self.bindir, "fail", self.log)
        env = dict(os.environ, PATH=str(self.bindir) + os.pathsep + os.environ.get("PATH", ""))
        proc = subprocess.run(["make", "--no-print-directory", "agy-validate-local"], cwd=str(_ROOT),
                              env=env, capture_output=True, text=True, timeout=120)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("agy-validate: FAIL: strict validation exit 1", proc.stderr)


class TestInstallerRecord(_GitRepo):
    """The A10 live installer proof, run against a stand-in test module in a tempfile repo."""

    def stand_in(self, body: str) -> None:
        _write(self.repo, "tests/__init__.py", "")
        _write(self.repo, "tests/test_atlasctl_antigravity.py",
               "import os, unittest\n\nclass TestLiveAgy(unittest.TestCase):\n%s\n" % body)
        self.commit("stand-in live test")

    def run_inst(self):
        record = pathlib.Path(self._tmp.name) / "inst.json"
        rc, out, err = self.run_main("installer-record", "--record", str(record),
                                     "--home", str(pathlib.Path(self._tmp.name) / "agyhome"))
        return rc, (json.loads(record.read_text()) if record.exists() else None), err

    def test_a_passing_live_run_is_recorded(self):
        self.stand_in("    def test_live(self):\n"
                      "        assert os.environ['ATLAS_LIVE_AGY'] == '1'\n"
                      "        assert os.environ['ATLAS_LIVE_AGY_HOME'].endswith('agyhome')\n")
        rc, data, err = self.run_inst()
        self.assertEqual(rc, 0, err)
        self.assertEqual((data["exit"], data["tests_run"], data["skipped"]), (0, 1, 0))
        self.assertEqual(data["atlas_commit"], self.head())
        self.assertEqual(he._installer_problems(data, self.head()), [])

    def test_a_skipped_live_run_fails(self):
        self.stand_in("    def test_live(self):\n        self.skipTest('NOT RUN')\n")
        rc, data, _ = self.run_inst()
        self.assertEqual(rc, 1)
        self.assertEqual(data["skipped"], 1)
        self.assertTrue(he._installer_problems(data, self.head()))

    def test_parse_unittest_output(self):
        self.assertEqual(he.parse_unittest_output("...\nRan 3 tests in 0.1s\n\nOK (skipped=1)\n"), (3, 1))
        self.assertEqual(he.parse_unittest_output("Ran 1 test in 0.1s\n\nOK\n"), (1, 0))
        self.assertEqual(he.parse_unittest_output("ImportError"), (None, 0))


# ----------------------------------------------------------------------------- pre-push hook

class TestPrePushHook(_GitRepo):
    """Owner (b): the hook is EXECUTED with real stdin ref lines and a stub `make` on PATH."""

    ZERO = "0" * 40

    def setUp(self):
        super().setUp()
        self.bindir = pathlib.Path(self._tmp.name) / "makebin"
        self.log = pathlib.Path(self._tmp.name) / "make.log"

    def push(self, lines, failing=(), candidate=False, real=False):
        """`real`: release-candidate and check-release run the REAL gate on this repository."""
        self.bindir.mkdir(exist_ok=True)
        fails = "".join('    %s) exit 1 ;;\n' % t for t in failing)
        answer = "candidate: stub" if candidate else "not-candidate: stub"
        gate = "%s %s --repo \"$PWD\"" % (sys.executable, _ROOT / "scripts" / "hostevidence.py")
        if real:
            cases = ("    release-candidate) exec %s candidate --rev \"$rev\" ;;\n"
                     "    check-release) exec %s check ;;\n" % (gate, gate))
        else:
            cases = "    release-candidate) echo '%s' ;;\n" % answer
        (self.bindir / "make").write_text(
            "#!/bin/sh\nt=''\nrev=HEAD\nfor a in \"$@\"; do case \"$a\" in RELEASE_REV=*) rev=${a#RELEASE_REV=} ;; "
            "-*|*=*) ;; *) [ -z \"$t\" ] && t=$a ;; esac; done\n"
            "printf '%%s\\n' \"$t\" >> '%s'\n"
            "case \"$t\" in\n%s%sesac\nexit 0\n"
            % (self.log, fails, cases))
        os.chmod(self.bindir / "make", 0o755)
        env = dict(os.environ, **_GIT_ENV)
        env["PATH"] = str(self.bindir) + os.pathsep + os.environ.get("PATH", "")
        env["HOME"] = self._tmp.name
        env.pop("ATLAS_NO_HOOK", None)
        proc = subprocess.run(["sh", str(_ROOT / ".githooks" / "pre-push"), "origin", "file:///x"],
                              cwd=str(self.repo), input="".join(l + "\n" for l in lines),
                              env=env, capture_output=True, text=True, timeout=60)
        made = self.log.read_text().splitlines() if self.log.exists() else []
        return proc.returncode, made, proc.stderr

    def tag(self, name, rev="HEAD"):
        _git(self.repo, "tag", "-a", name, "-m", name, rev)
        return _git(self.repo, "rev-parse", name)

    def line(self, ref, sha):
        return "%s %s %s %s" % (ref, sha, ref, self.ZERO)

    def test_a_development_branch_push_runs_ci_only(self):
        rc, made, _ = self.push([self.line("refs/heads/main", self.head())])
        self.assertEqual((rc, made), (0, ["ci", "release-candidate"]))

    def test_a_feature_branch_push_never_asks(self):
        rc, made, _ = self.push([self.line("refs/heads/feature", self.head())])
        self.assertEqual((rc, made), (0, ["ci"]))

    def test_a_version_bump_on_main_runs_check_release_before_the_push(self):
        rc, made, _ = self.push([self.line("refs/heads/main", self.head())], candidate=True)
        self.assertEqual((rc, made), (0, ["ci", "release-candidate", "check-release"]))

    def test_a_version_bump_on_main_with_a_red_gate_is_refused(self):
        rc, made, err = self.push([self.line("refs/heads/main", self.head())], candidate=True,
                                  failing=("check-release",))
        self.assertNotEqual(rc, 0)
        self.assertIn("'make check-release' is red", err)

    def test_a_support_flip_without_a_bump_on_main_is_refused_by_the_real_gate(self):
        """The final review's reproduction, through the hook and the real gate."""
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        self.set_claims("supported")
        _write(self.repo, "references/host-evidence/antigravity.json", "{}")
        self.commit("empty record")
        rc, made, err = self.push([self.line("refs/heads/main", self.head())], real=True)
        self.assertNotEqual(rc, 0)
        self.assertEqual(made, ["ci", "release-candidate", "check-release"])
        self.assertIn("'make check-release' is red", err)

    def test_a_development_commit_on_main_passes_the_real_gate(self):
        _git(self.repo, "tag", "-a", "v1.0.0", "-m", "r")
        _write(self.repo, "scripts/core.py", "X = 5\n")
        self.commit("dev")
        rc, made, _ = self.push([self.line("refs/heads/main", self.head())], real=True)
        self.assertEqual((rc, made), (0, ["ci", "release-candidate"]))

    def test_a_release_candidate_on_main_not_at_head_is_refused(self):
        old = self.head()
        _write(self.repo, "later.txt", "x\n")
        self.commit("later")
        rc, made, err = self.push([self.line("refs/heads/main", old)], candidate=True)
        self.assertNotEqual(rc, 0)
        self.assertNotIn("check-release", made)
        self.assertIn("not the checked-out", err)

    def test_a_release_tag_at_head_runs_check_release(self):
        sha = self.tag("v1.0.0")
        rc, made, _ = self.push([self.line("refs/tags/v1.0.0", sha)])
        self.assertEqual((rc, made), (0, ["ci", "check-release"]))

    def test_a_failing_check_release_blocks_the_tag_push(self):
        sha = self.tag("v1.0.0")
        rc, made, err = self.push([self.line("refs/tags/v1.0.0", sha)], failing=("check-release",))
        self.assertNotEqual(rc, 0)
        self.assertEqual(made, ["ci", "check-release"])
        self.assertIn("'make check-release' is red", err)

    def test_an_older_release_tag_is_skipped_with_a_note(self):
        """`git push --tags` must not be refused because of an older tag elsewhere."""
        sha = self.tag("v0.9.0")
        _write(self.repo, "later.txt", "x\n")
        self.commit("later")
        rc, made, err = self.push([self.line("refs/tags/v0.9.0", sha)])
        self.assertEqual((rc, made), (0, ["ci"]))
        self.assertIn("v0.9.0 is not at the checked-out HEAD", err)

    def test_push_tags_judges_the_tag_at_head_and_skips_the_rest(self):
        old = self.tag("v0.9.0")
        _write(self.repo, "later.txt", "x\n")
        self.commit("later")
        new = self.tag("v1.0.0")
        rc, made, _ = self.push([self.line("refs/tags/v0.9.0", old), self.line("refs/tags/v1.0.0", new)])
        self.assertEqual((rc, made), (0, ["ci", "check-release"]))

    def test_a_non_release_tag_runs_ci_only(self):
        for name in ("nightly", "v1.0.0-rc1", "v1.2"):
            if self.log.exists():
                self.log.unlink()
            sha = self.tag(name)
            rc, made, _ = self.push([self.line("refs/tags/%s" % name, sha)])
            self.assertEqual((rc, made), (0, ["ci"]), name)

    def test_a_red_ci_still_blocks_and_skips_check_release(self):
        sha = self.tag("v1.0.0")
        rc, made, err = self.push([self.line("refs/tags/v1.0.0", sha)], failing=("ci",))
        self.assertNotEqual(rc, 0)
        self.assertEqual(made, ["ci"])
        self.assertIn("'make ci' is red", err)

    def test_a_pure_deletion_runs_nothing(self):
        rc, made, _ = self.push(["(delete) %s refs/tags/v1.0.0 %s" % (self.ZERO, self.head())])
        self.assertEqual((rc, made), (0, []))

    def test_the_recursion_guard_still_holds(self):
        sha = self.tag("v1.0.0")
        with mock.patch.dict(os.environ, {"ATLAS_NO_HOOK": "1"}):
            env = dict(os.environ, **_GIT_ENV)
        proc = subprocess.run(["sh", str(_ROOT / ".githooks" / "pre-push")], cwd=str(self.repo),
                              input=self.line("refs/tags/v1.0.0", sha) + "\n",
                              env=dict(env, ATLAS_NO_HOOK="1", PATH="/nonexistent:" + os.environ["PATH"]),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)


# ----------------------------------------------------------------------------- CLI + wiring

class TestMain(_GitRepo):

    def test_check_passes_and_says_why(self):
        rc, out, _ = self.run_main("check")
        self.assertEqual(rc, 0)
        self.assertIn("host-evidence: OK", out)

    def test_check_fails_with_exit_1_and_names_the_problem(self):
        self.set_claims("supported")
        rc, out, err = self.run_main("check")
        self.assertEqual(rc, 1)
        self.assertIn("is not committed", err)
        self.assertIn("FAILED", out)

    def test_drift_reads_the_working_tree(self):
        _write(self.repo, he.README, "# no table\n")
        rc, _, err = self.run_main("drift")
        self.assertEqual(rc, 1)
        self.assertIn("markers are missing", err)

    def test_readme_write_repairs_drift(self):
        readme = (self.repo / he.README).read_text().replace("| experimental |", "| supported |")
        _write(self.repo, he.README, readme)
        self.assertEqual(self.run_main("readme", "--write")[0], 0)
        self.assertEqual(self.run_main("drift")[0], 0)

    def test_an_unreadable_claim_file_is_exit_2(self):
        _write(self.repo, he.CLAIM_FILE, "{not json")
        self.commit("break claims")
        self.assertEqual(self.run_main("check")[0], 2)


class TestWiring(unittest.TestCase):
    """The gate sits where the release passes through (rule 2.3)."""

    def setUp(self):
        self.make = (_ROOT / "Makefile").read_text(encoding="utf-8")

    def _recipe(self, target):
        lines = self.make.splitlines()
        i = next(n for n, l in enumerate(lines) if l.startswith(target + ":"))
        return lines[i], lines[i + 1]

    def test_check_release_contains_the_existing_discipline(self):
        head, body = self._recipe("check-release")
        self.assertIn("check-release-discipline", head)
        self.assertIn("scripts/hostevidence.py check --rev", body)

    def test_ci_runs_the_release_mode_gate_the_drift_check_and_the_agy_step(self):
        ci, _ = self._recipe("ci")
        for target in ("check-release-discipline", "check-host-evidence", "check-host-claims",
                       "agy-validate-local", "test"):
            self.assertIn(" %s " % target, ci + " ")
        self.assertIn("--mode release", self._recipe("check-host-evidence")[1])


class TestHostBundleAgyIsolation(unittest.TestCase):
    """m4: test_hostbundle's real-agy test must not see the operator's HOME."""

    def test_the_live_agy_call_gets_an_isolated_env(self):
        src = (_ROOT / "tests" / "test_hostbundle.py").read_text(encoding="utf-8")
        block = src[src.index("class TestAgyStrictValidation"):]
        self.assertIn("env=", block)
        self.assertIn('"HOME": home', block)


class TestCommittedTree(unittest.TestCase):
    """The real repository, read from HEAD in the same mode `make ci` uses."""

    def setUp(self):
        self.reader = he.GitReader(_ROOT, "HEAD")
        self.claims = he.load_claims(self.reader.read(he.CLAIM_FILE))

    def test_antigravity_is_not_claimed_as_supported_without_evidence(self):
        if self.claims["hosts"]["antigravity"] == "supported":
            self.assertIsNotNone(self.reader.read("%s/antigravity.json" % he.EVIDENCE_DIR))
        else:
            self.assertIn(self.claims["hosts"]["antigravity"], ("experimental", "unsupported"))

    def test_every_host_is_in_the_claim_file(self):
        self.assertEqual(sorted(self.claims["hosts"]), sorted(he.REQUIRED_HOSTS))

    def test_antigravity_needs_the_full_floor(self):
        self.assertEqual(self.claims["evidence_required"]["antigravity"]["required_scenarios"], _REQUIRED)

    def test_no_claim_is_made_anywhere_at_head(self):
        self.assertEqual(he.claim_problems(self.reader, self.claims), [])

    def test_the_real_tree_passes_in_ci_mode(self):
        problems, _ = he.check(_ROOT, "HEAD", "release")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
