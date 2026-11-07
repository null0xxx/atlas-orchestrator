"""The release gate refuses a host claim that has no evidence bound to the release (A11, #39).

Every guard in ``scripts/hostevidence.py`` has a test here that breaks the thing it
guards and asserts the gate says so (rule 1.2). The end-to-end classes build real
throwaway git repositories, because the SHA binding is a statement about git
history and a mocked history would prove nothing about it.

Acceptance criteria (#39) and the tests that carry them:

* README or manifests claim Antigravity support without evidence -> fail:
  ``TestGateEndToEnd.test_supported_without_a_record_fails``,
  ``test_readme_prose_claim_while_experimental_fails``,
  ``test_manifest_prose_claim_while_experimental_fails``.
* Evidence for a different SHA does not satisfy the gate:
  ``test_a_code_change_after_the_evidenced_commit_fails``,
  ``test_a_non_ancestor_commit_fails``, ``test_a_bundle_digest_mismatch_fails``.
* Local CI green without ``agy``, NOT RUN recorded:
  ``TestAgyValidate.test_absent_agy_prints_not_run_and_passes``,
  ``TestCommittedTree.test_the_real_tree_passes_the_gate``.
* Strict validation and the native run on the same release candidate:
  ``TestEvidenceSchema.test_validate_at_a_different_commit_is_refused``.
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
import unittest
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from scripts import hostevidence as he  # noqa: E402

_REQUIRED = ["failing", "hostile", "inject", "resume", "stop-acceptance",
             "stop-permission", "stop-scope", "tworuns"]


def _claims(antigravity: str = "experimental") -> dict:
    return {
        "schema": 1,
        "display_names": {"antigravity": "Antigravity CLI", "claude-code": "Claude Code"},
        "evidence_required": {"antigravity": {"bundle": "dist/antigravity",
                                              "required_scenarios": list(_REQUIRED)}},
        "hosts": {"antigravity": antigravity, "claude-code": "supported"},
        "manifests": [".claude-plugin/*.json"],
    }


def _scenario(kind: str, commit: str, digest: str, final="VERIFIED") -> dict:
    return {
        "kind": kind, "result": "PASS", "reasons": [],
        "commands": {"run": "agy -p ..."}, "agy_exit": {"run": 0},
        "run_ids": ["r-20261107T000000Z-abcd"], "sessions": ["s-1"],
        "roles_models": [{"role": "context-scout", "model": "flash", "dispatch_id": "c-1"},
                         {"role": "elite-coder", "model": "pro", "dispatch_id": "c-2"}],
        "final_status": [final], "evidence": ["out/x.ndjson"],
        "atlas_commit": commit, "bundle_tree_sha256": digest,
    }


def _record(commit: str, digest: str) -> dict:
    scenarios = {"happy": _scenario("complete", commit, digest)}
    for name in _REQUIRED:
        kind = "stop" if name.startswith("stop-") else name
        final = "UNVERIFIED" if name == "failing" else "VERIFIED"
        scenarios[name] = _scenario(kind, commit, digest, final)
    return {
        "atlas_commit": commit, "bundle_tree_sha256": digest,
        "agy_version": "1.5.2", "auth_mode": "oauth", "environment": "disposable-vm",
        "validate": {"command": "agy plugin validate dist/antigravity --strict --json", "exit": 0,
                     "atlas_commit": commit, "bundle_tree_sha256": digest},
        "scenarios": scenarios,
    }


_C = "a" * 40
_D = "b" * 64


class TestEvidenceSchema(unittest.TestCase):
    """Pure judgments over one record; each test breaks exactly one field."""

    spec = {"bundle": "dist/antigravity", "required_scenarios": _REQUIRED}

    def problems(self, record):
        return he.evidence_problems(record, "antigravity", self.spec)

    def assertBlocked(self, record, needle):
        found = self.problems(record)
        self.assertTrue(any(needle in p for p in found), "%r not in %r" % (needle, found))

    def test_a_complete_record_has_no_problems(self):
        self.assertEqual(self.problems(_record(_C, _D)), [])

    def test_a_missing_top_level_key_is_refused(self):
        r = _record(_C, _D)
        del r["auth_mode"]
        self.assertBlocked(r, "missing key 'auth_mode'")

    def test_a_short_commit_id_is_refused(self):
        r = _record(_C, _D)
        r["atlas_commit"] = r["validate"]["atlas_commit"] = "abc123"
        self.assertBlocked(r, "is not a 40-hex commit id")

    def test_a_malformed_digest_is_refused(self):
        r = _record(_C, _D)
        r["bundle_tree_sha256"] = r["validate"]["bundle_tree_sha256"] = "xyz"
        self.assertBlocked(r, "is not a sha256 hex digest")

    def test_an_empty_environment_is_refused(self):
        r = _record(_C, _D)
        r["environment"] = " "
        self.assertBlocked(r, "environment is empty")

    def test_validate_exit_nonzero_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["exit"] = 1
        self.assertBlocked(r, "strict validation exit is 1, not 0")

    def test_validate_exit_true_is_not_zero(self):
        r = _record(_C, _D)
        r["validate"]["exit"] = False  # bool is an int in Python; it must not pass for 0
        self.assertBlocked(r, "strict validation exit is False")

    def test_validate_without_strict_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["command"] = "agy plugin validate dist/antigravity --json"
        self.assertBlocked(r, "is not `agy plugin validate --strict --json`")

    def test_validate_with_an_extra_flag_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["command"] = "agy plugin validate --strict --json --lenient"
        self.assertBlocked(r, "is not `agy plugin validate --strict --json`")

    def test_a_different_program_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["command"] = "echo plugin validate --strict --json"
        self.assertBlocked(r, "is not `agy plugin validate --strict --json`")

    def test_the_exact_spec_command_is_accepted(self):
        r = _record(_C, _D)
        r["validate"]["command"] = "agy plugin validate --strict --json"
        self.assertEqual(self.problems(r), [])

    def test_validate_at_a_different_commit_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["atlas_commit"] = "c" * 40
        self.assertBlocked(r, "both must be the same release candidate")

    def test_validate_on_a_different_bundle_is_refused(self):
        r = _record(_C, _D)
        r["validate"]["bundle_tree_sha256"] = "c" * 64
        self.assertBlocked(r, "strict validation saw bundle")

    def test_a_not_run_scenario_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["inject"]["result"] = "NOT_RUN"
        self.assertBlocked(r, "scenario inject is NOT_RUN")

    def test_a_fail_scenario_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["stop-scope"]["result"] = "FAIL"
        self.assertBlocked(r, "scenario stop-scope is FAIL")

    def test_an_unknown_result_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["resume"]["result"] = "SKIPPED"
        self.assertBlocked(r, "has result 'SKIPPED'")

    def test_a_dispatch_without_its_model_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["hostile"]["roles_models"][1]["model"] = None
        self.assertBlocked(r, "scenario hostile: roles_models[1] has no model")

    def test_a_dispatch_without_its_id_blocks(self):
        r = _record(_C, _D)
        del r["scenarios"]["happy"]["roles_models"][0]["dispatch_id"]
        self.assertBlocked(r, "roles_models[0] has no dispatch_id")

    def test_no_complete_scenario_blocks(self):
        r = _record(_C, _D)
        del r["scenarios"]["happy"]
        self.assertBlocked(r, "no `complete` scenario PASSED")

    def test_a_complete_scenario_ending_unverified_does_not_count(self):
        r = _record(_C, _D)
        r["scenarios"]["happy"]["final_status"] = ["UNVERIFIED"]
        self.assertBlocked(r, "no `complete` scenario PASSED")

    def test_a_complete_scenario_without_run_ids_does_not_count(self):
        r = _record(_C, _D)
        r["scenarios"]["happy"]["run_ids"] = []
        self.assertBlocked(r, "no `complete` scenario PASSED")

    def test_a_complete_scenario_without_dispatches_does_not_count(self):
        r = _record(_C, _D)
        r["scenarios"]["happy"]["roles_models"] = []
        self.assertBlocked(r, "no `complete` scenario PASSED")

    def test_a_scalar_verified_final_status_is_accepted(self):
        r = _record(_C, _D)
        r["scenarios"]["happy"]["final_status"] = "VERIFIED"
        self.assertEqual(self.problems(r), [])

    def test_a_required_scenario_that_is_absent_blocks(self):
        r = _record(_C, _D)
        del r["scenarios"]["tworuns"]
        self.assertBlocked(r, "required scenario tworuns is absent")

    def test_a_scenario_missing_a_schema_key_blocks(self):
        r = _record(_C, _D)
        del r["scenarios"]["resume"]["sessions"]
        self.assertBlocked(r, "scenario resume is missing sessions")

    def test_a_scenario_run_at_another_commit_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["resume"]["atlas_commit"] = "c" * 40
        self.assertBlocked(r, "scenario resume was run at atlas_commit")

    def test_a_scenario_run_on_another_bundle_blocks(self):
        r = _record(_C, _D)
        r["scenarios"]["resume"]["bundle_tree_sha256"] = "c" * 64
        self.assertBlocked(r, "scenario resume was run at bundle_tree_sha256")


class TestChangedPaths(unittest.TestCase):

    def test_evidence_and_release_notes_are_allowed(self):
        self.assertEqual(he.changed_path_problems(
            ["references/host-evidence/antigravity.json", "CHANGELOG.md"], _C), [])

    def test_anything_else_is_named(self):
        found = he.changed_path_problems(["CHANGELOG.md", "scripts/x.py",
                                          "references/host-evidence-not/x"], _C)
        self.assertEqual(len(found), 1)
        self.assertIn("scripts/x.py", found[0])
        self.assertIn("references/host-evidence-not/x", found[0])


class TestClaims(unittest.TestCase):

    def test_the_table_round_trips(self):
        claims = _claims()
        readme = "intro\n\n" + he.render_table(claims) + "\n\ntail\n"
        self.assertEqual(he.readme_drift(readme, claims), [])
        self.assertEqual(he.rewrite_readme(readme, claims), readme)

    def test_an_edited_table_drifts(self):
        claims = _claims()
        readme = he.render_table(claims).replace("experimental", "supported")
        self.assertIn("differs from", he.readme_drift(readme, claims)[0])

    def test_a_status_change_without_regeneration_drifts(self):
        readme = he.render_table(_claims("experimental"))
        self.assertTrue(he.readme_drift(readme, _claims("supported")))

    def test_missing_markers_are_drift(self):
        self.assertIn("markers are missing", he.readme_drift("no table here", _claims())[0])

    def test_a_support_sentence_for_a_non_supported_host_is_found(self):
        found = he.prose_claims("Atlas now supports Antigravity natively.", _claims(), "README.md")
        self.assertEqual(len(found), 1)
        self.assertIn("antigravity", found[0])

    def test_the_agy_alias_is_a_host_name(self):
        self.assertTrue(he.prose_claims("Works with agy out of the box.", _claims(), "x"))

    def test_a_negated_sentence_is_not_a_claim(self):
        self.assertEqual(he.prose_claims("Antigravity is not yet supported.", _claims(), "x"), [])

    def test_a_supported_host_may_be_claimed(self):
        self.assertEqual(he.prose_claims("Atlas supports Claude Code.", _claims(), "x"), [])
        self.assertEqual(he.prose_claims("Atlas supports Antigravity.", _claims("supported"), "x"), [])

    def test_a_host_mention_without_a_claim_is_fine(self):
        self.assertEqual(he.prose_claims("The Antigravity bundle lives in dist/.", _claims(), "x"), [])

    def test_a_structural_support_key_in_a_manifest_is_refused(self):
        found = he.manifest_claims({"name": "x", "nested": {"supportedHosts": ["antigravity"]}},
                                   _claims(), "m.json")
        self.assertTrue(any("'supportedHosts'" in p for p in found))

    def test_a_manifest_description_claim_is_found(self):
        found = he.manifest_claims({"description": "Production-grade Antigravity adapter"},
                                   _claims(), "m.json")
        self.assertTrue(found)
        self.assertIn("m.json:description", found[0])

    def test_a_host_keyword_is_not_a_claim(self):
        self.assertEqual(he.manifest_claims({"keywords": ["antigravity"]}, _claims(), "m.json"), [])

    def test_an_invalid_status_is_an_input_error(self):
        bad = _claims()
        bad["hosts"]["antigravity"] = "beta"
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(bad))

    def test_evidence_for_an_unknown_host_is_an_input_error(self):
        bad = _claims()
        bad["evidence_required"]["nohost"] = {"bundle": "x", "required_scenarios": []}
        with self.assertRaises(he.GateInputError):
            he.load_claims(json.dumps(bad))

    def test_which_hosts_need_evidence_is_data(self):
        self.assertEqual(he.hosts_needing_evidence(_claims("experimental")), [])
        self.assertEqual(he.hosts_needing_evidence(_claims("supported")), ["antigravity"])


# ----------------------------------------------------------------------------- git fixtures

_GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(repo: pathlib.Path, *args: str) -> str:
    env = dict(os.environ, **_GIT_ENV)
    env["HOME"] = str(repo.parent)  # no user config leaks into the fixture
    return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def _write(repo: pathlib.Path, rel: str, text: str, mode: int = 0o644) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    os.chmod(p, mode)


class _GitRepo(unittest.TestCase):
    """A throwaway release repository: claim file, README, one manifest, a bundle."""

    status = "experimental"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        self.set_claims(self.status, commit=False)
        _write(self.repo, ".claude-plugin/plugin.json", json.dumps({"name": "x", "keywords": ["antigravity"]}))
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
        _write(self.repo, he.README, "# x\n\n" + he.render_table(claims) + "\n")
        if commit:
            self.commit("claims: antigravity %s" % status)

    def commit(self, msg: str) -> str:
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", msg)
        return _git(self.repo, "rev-parse", "HEAD")

    def add_evidence(self, record: dict | None = None, commit: str | None = None) -> str:
        """Evidence for `commit` (default: HEAD now), committed on top of it."""
        commit = commit or _git(self.repo, "rev-parse", "HEAD")
        if record is None:
            record = _record(commit, he.tree_digest_git(self.repo, commit, "dist/antigravity"))
        _write(self.repo, "references/host-evidence/antigravity.json", json.dumps(record, indent=2))
        return self.commit("evidence")

    def gate(self) -> list[str]:
        problems, _ = he.check(self.repo)
        return problems

    def assertGateFails(self, needle: str) -> None:
        problems = self.gate()
        self.assertTrue(any(needle in p for p in problems), "%r not in %r" % (needle, problems))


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
        self.assertGateFails("references/host-evidence/antigravity.json does not exist")

    def test_supported_with_evidence_for_this_commit_passes(self):
        self.set_claims("supported")
        self.add_evidence()
        problems, notes = he.check(self.repo)
        self.assertEqual(problems, [])
        self.assertTrue(any("supported, evidence bound to" in n for n in notes))

    def test_release_notes_after_the_evidence_are_allowed(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "CHANGELOG.md", "# Changelog\n\n## [9.9.9]\n")
        self.commit("release notes")
        self.assertEqual(self.gate(), [])

    def test_a_code_change_after_the_evidenced_commit_fails(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 2\n")
        self.commit("code change after evidence")
        self.assertGateFails("scripts/core.py")
        self.assertGateFails("the evidence is for a different artifact")

    def test_a_code_file_renamed_into_the_evidence_directory_is_still_named(self):
        """Rename detection would report only the new (allowed) path and hide the deletion."""
        self.set_claims("supported")
        self.add_evidence()
        _git(self.repo, "mv", "scripts/core.py", "references/host-evidence/core.py")
        self.commit("hide a code change as evidence")
        self.assertGateFails("scripts/core.py")

    def test_evidence_naming_an_older_commit_fails(self):
        self.set_claims("supported")
        old = _git(self.repo, "rev-parse", "HEAD~1")
        self.add_evidence(commit=old)
        self.assertGateFails("references/host-support.json")  # the claim flip came after `old`

    def test_a_non_ancestor_commit_fails(self):
        self.set_claims("supported")
        _git(self.repo, "checkout", "-q", "-b", "side")
        _write(self.repo, "side.txt", "x\n")
        side = self.commit("side")
        _git(self.repo, "checkout", "-q", "main")
        digest = he.tree_digest_git(self.repo, "HEAD", "dist/antigravity")
        self.add_evidence(_record(side, digest))
        self.assertGateFails("is not an ancestor of HEAD")

    def test_an_unknown_commit_cannot_be_verified(self):
        self.set_claims("supported")
        digest = he.tree_digest_git(self.repo, "HEAD", "dist/antigravity")
        self.add_evidence(_record("d" * 40, digest))
        self.assertGateFails("CANNOT VERIFY: atlas_commit")

    def test_a_bundle_digest_mismatch_fails(self):
        self.set_claims("supported")
        head = _git(self.repo, "rev-parse", "HEAD")
        self.add_evidence(_record(head, "e" * 64))
        self.assertGateFails("the evidenced bundle is not the one being released")

    def test_a_bundle_absent_at_head_fails(self):
        self.set_claims("supported")
        head = _git(self.repo, "rev-parse", "HEAD")
        self.add_evidence(_record(head, he.tree_digest_git(self.repo, head, "dist/antigravity")))
        _git(self.repo, "rm", "-q", "-r", "dist/antigravity")
        self.commit("drop the bundle")
        self.assertGateFails("dist/antigravity is absent at HEAD")

    def test_a_merge_base_error_is_cannot_verify_not_a_pass(self):
        self.set_claims("supported")
        head = _git(self.repo, "rev-parse", "HEAD")
        real = he._git

        def broken(repo, *args, **kw):
            if args and args[0] == "merge-base":
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: simulated")
            return real(repo, *args, **kw)

        with mock.patch.object(he, "_git", side_effect=broken):
            found = he.binding_problems(self.repo, head)
        self.assertEqual(len(found), 1)
        self.assertIn("CANNOT VERIFY: git merge-base failed", found[0])

    def test_an_exec_bit_change_in_the_bundle_changes_the_digest(self):
        before = he.tree_digest_git(self.repo, "HEAD", "dist/antigravity")
        os.chmod(self.repo / "dist/antigravity/hooks/run.sh", 0o644)
        self.commit("drop exec bit")
        self.assertNotEqual(before, he.tree_digest_git(self.repo, "HEAD", "dist/antigravity"))

    def test_validate_exit_nonzero_fails_end_to_end(self):
        self.set_claims("supported")
        head = _git(self.repo, "rev-parse", "HEAD")
        record = _record(head, he.tree_digest_git(self.repo, head, "dist/antigravity"))
        record["validate"]["exit"] = 1
        self.add_evidence(record)
        self.assertGateFails("strict validation exit is 1")

    def test_a_not_run_scenario_fails_end_to_end(self):
        self.set_claims("supported")
        head = _git(self.repo, "rev-parse", "HEAD")
        record = _record(head, he.tree_digest_git(self.repo, head, "dist/antigravity"))
        record["scenarios"]["hostile"]["result"] = "NOT_RUN"
        self.add_evidence(record)
        self.assertGateFails("scenario hostile is NOT_RUN")

    def test_a_dirty_tree_fails_while_evidence_is_required(self):
        self.set_claims("supported")
        self.add_evidence()
        _write(self.repo, "scripts/core.py", "X = 3\n")
        self.assertGateFails("the working tree is not clean")

    def test_a_dirty_tree_is_fine_while_no_evidence_is_required(self):
        _write(self.repo, "scripts/core.py", "X = 3\n")
        self.assertEqual(self.gate(), [])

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

    def test_manifest_prose_claim_while_experimental_fails(self):
        _write(self.repo, ".claude-plugin/plugin.json",
               json.dumps({"name": "x", "description": "Production-ready for Antigravity."}))
        self.commit("manifest claim")
        self.assertGateFails(".claude-plugin/plugin.json:description: claims support for antigravity")

    def test_a_manifest_glob_matching_nothing_fails(self):
        claims = _claims()
        claims["manifests"].append("runtimes/*/runtime.json")
        _write(self.repo, he.CLAIM_FILE, json.dumps(claims))
        self.commit("stale manifest list")
        self.assertGateFails("matches no file (stale list)")


class TestCiModeJudgesReleaseCommits(_GitRepo):
    """`check --when-tagged` (the `make ci` mode): evidence on v*-tagged HEADs only."""

    def test_an_untagged_head_skips_evidence_and_says_so(self):
        self.set_claims("supported")
        problems, notes = he.check(self.repo, when_tagged=True)
        self.assertEqual(problems, [])
        self.assertTrue(any("no v* release tag" in n for n in notes))

    def test_a_tagged_head_without_evidence_fails(self):
        self.set_claims("supported")
        _git(self.repo, "tag", "-a", "v9.9.9", "-m", "release")
        problems, _ = he.check(self.repo, when_tagged=True)
        self.assertTrue(any("does not exist" in p for p in problems), problems)

    def test_a_non_release_tag_does_not_trigger(self):
        self.set_claims("supported")
        _git(self.repo, "tag", "nightly")
        self.assertEqual(he.check(self.repo, when_tagged=True)[0], [])

    def test_claims_are_judged_even_untagged(self):
        _write(self.repo, he.README, "# no table\n")
        problems, _ = he.check(self.repo, when_tagged=True)
        self.assertTrue(any("markers are missing" in p for p in problems))

    def test_a_tagged_head_with_bound_evidence_passes(self):
        self.set_claims("supported")
        self.add_evidence()
        _git(self.repo, "tag", "-a", "v9.9.9", "-m", "release")
        self.assertEqual(he.check(self.repo, when_tagged=True)[0], [])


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
        self.assertIn("scripts/hostevidence.py check", body)

    def test_ci_runs_the_tagged_gate_the_agy_step_and_keeps_the_discipline(self):
        ci, _ = self._recipe("ci")
        for target in ("check-release-discipline", "check-host-evidence", "agy-validate-local", "test"):
            self.assertIn(" %s " % target, ci + " ")
        self.assertIn("--when-tagged", self._recipe("check-host-evidence")[1])

    def test_pre_push_runs_check_release_for_release_tags(self):
        hook = (_ROOT / ".githooks" / "pre-push").read_text(encoding="utf-8")
        self.assertIn("refs/tags/v*", hook)
        self.assertIn("if ! make check-release; then", hook)


class TestDigest(unittest.TestCase):
    """Byte compatibility with the live kit's ``tree_digest``.

    The golden value below was produced by the kit's own function (copied verbatim)
    on this exact fixture on 2026-11-07; it pins component-wise sort order
    (``a-b/x`` vs ``a/b`` vs ``a.b``), the exec bit, a symlink and non-ASCII names.
    """

    GOLDEN = "eb300d1ac1f54c939474f803bbde6c3953e41a3ad1290424bfacd5adca9f3469"

    def _fixture(self, root: pathlib.Path) -> pathlib.Path:
        b = root / "bundle"
        for rel in ("a-b/x", "a/b", "a.b", "a/c/d", "Z", "é"):
            _write(b, rel, rel)
        _write(b, "run.sh", "#!/bin/sh\n", 0o755)
        os.symlink("a/b", b / "link")
        return b

    def test_filesystem_digest_matches_the_kit_golden_value(self):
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

    def test_an_absent_bundle_has_no_digest(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(he.tree_digest_fs(pathlib.Path(d) / "nope"))

    def test_a_directory_entry_contributes(self):
        self.assertNotEqual(he.digest_entries([("a", "D", None)]), he.digest_entries([]))


class TestFromSummary(unittest.TestCase):
    """The converter turns the kit's out/summary.json into a record the gate accepts."""

    def _summary(self):
        rec = _record(_C, _D)
        scenarios = {}
        for name, sc in rec["scenarios"].items():
            sc = dict(sc, scenario=name, runs=[{"bulky": True}], stream={}, ledger_copy="ledger/x")
            scenarios[name] = sc
        return {"plugin_root": "/x", "data": "/y", "preflight": {},
                "provenance": {"atlas_commit": _C, "bundle_tree_sha256": _D, "agy_version": "1.5.2",
                               "auth_mode": "oauth", "environment": "disposable-vm", "drift": False},
                "scenarios": scenarios}

    def _validate(self):
        return {"command": "agy plugin validate dist/antigravity --strict --json", "exit": 0,
                "atlas_commit": _C, "bundle_tree_sha256": _D, "errors": 0, "warnings": 0,
                "report": {"findings": []}}

    def test_the_converted_record_passes_the_schema(self):
        record = he.from_summary(self._summary(), self._validate())
        self.assertEqual(he.evidence_problems(record, "antigravity",
                                              {"required_scenarios": _REQUIRED}), [])
        self.assertNotIn("runs", record["scenarios"]["happy"])  # bulky kit internals dropped
        self.assertNotIn("report", record["validate"])

    def test_provenance_drift_is_refused(self):
        s = self._summary()
        s["provenance"]["drift"] = True
        with self.assertRaises(he.GateInputError):
            he.from_summary(s, self._validate())

    def test_the_cli_writes_the_record(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "s.json").write_text(json.dumps(self._summary()))
            (d / "v.json").write_text(json.dumps(self._validate()))
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = he.main(["from-summary", str(d / "s.json"), str(d / "v.json"), "--out", str(d / "r.json")])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((d / "r.json").read_text())["atlas_commit"], _C)
            self.assertEqual(err.getvalue(), "")


class TestAgyValidate(unittest.TestCase):

    def test_absent_agy_prints_not_run_and_passes(self):
        out = io.StringIO()
        with mock.patch.object(he.shutil, "which", return_value=None), contextlib.redirect_stdout(out):
            rc = he.main(["agy-validate"])
        self.assertEqual(rc, 0)
        self.assertIn("NOT RUN: agy not installed", out.getvalue())


class TestMain(_GitRepo):

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = he.main(["--repo", str(self.repo), *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_check_passes_and_says_why(self):
        rc, out, _ = self.run_main("check")
        self.assertEqual(rc, 0)
        self.assertIn("host-evidence: OK", out)

    def test_check_fails_with_exit_1_and_names_the_problem(self):
        self.set_claims("supported")
        rc, out, err = self.run_main("check")
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)
        self.assertIn("FAILED", out)

    def test_drift_fails_with_exit_1(self):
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
        self.assertEqual(self.run_main("check")[0], 2)

    def test_digest_prints_the_git_digest(self):
        rc, out, _ = self.run_main("digest")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), he.tree_digest_git(self.repo, "HEAD", "dist/antigravity"))


class TestCommittedTree(unittest.TestCase):
    """The real repository: the honest initial claim, and a passing gate."""

    def setUp(self):
        self.claims = he.load_claims((_ROOT / he.CLAIM_FILE).read_text(encoding="utf-8"))

    def test_antigravity_is_not_claimed_as_supported_without_evidence(self):
        if self.claims["hosts"]["antigravity"] == "supported":
            self.assertTrue((_ROOT / he.EVIDENCE_DIR / "antigravity.json").is_file())
        else:
            self.assertIn(self.claims["hosts"]["antigravity"], ("experimental", "unsupported"))

    def test_every_host_the_readme_names_is_in_the_claim_file(self):
        self.assertEqual(sorted(self.claims["hosts"]),
                         ["antigravity", "claude-code", "codex", "opencode"])

    def test_antigravity_needs_live_evidence(self):
        self.assertIn("antigravity", self.claims["evidence_required"])
        self.assertEqual(sorted(self.claims["evidence_required"]["antigravity"]["required_scenarios"]),
                         _REQUIRED)

    def test_every_manifest_pattern_matches_and_none_claims(self):
        self.assertEqual(he.claim_problems(_ROOT, self.claims), [])

    def test_the_real_tree_passes_the_gate(self):
        problems, _ = he.check(_ROOT)
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
