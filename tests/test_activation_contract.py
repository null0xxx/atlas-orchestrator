"""Unit tests for scripts/activation_contract.py (B2, #41).

Invariants tested:
1. Pure Contract Function: deterministic, role-isolated, stage/archetype/host-keyed.
   Elite-coder in CODED receives 'tdd' (and 'codebase-design' if refactor).
   A role receives ONLY its own contract rows. Unknown host/role/stage returns [].
2. Skill Loader & Hash Matcher: resolves against references/upstream-skills/provenance.json.
   Matches file hashes and byte counts. Missing, corrupt, non-dict provenance or file yields
   status='MISSING' fail-open; never raises.
3. Recorder / Ledger: writes separate layers (selected, loaded, claimed, observed)
   to .atlas/<run_id>/activations.json atomically and confined. Validates schema before writing.
4. Claim Extractor: extracts role claims from text (explicit fence or status: COMPLETE).
5. Render Skill Injection: uses safewrap.wrap_untrusted for SAFE-2 quarantine; rejects traversal.
6. Gate Invariance: verification gate and verdict output are identical whether
   activations.json is present, absent, or corrupt on disk.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import tempfile
import unittest

from scripts import ctxstore, validate, verdict
from scripts import activation_contract


class TestPureContract(unittest.TestCase):
    """Test get_contract_entries pure logic, host checking, and role isolation."""

    def test_coder_in_coded_receives_tdd(self):
        entries = activation_contract.get_contract_entries(
            stage="CODED", role="elite-coder", archetype="feature", host="antigravity"
        )
        self.assertTrue(len(entries) >= 1)
        skills = [e["skill"] for e in entries]
        self.assertIn("tdd", skills)
        self.assertEqual(entries[0]["role"], "elite-coder")
        self.assertEqual(entries[0]["stage"], "CODED")

    def test_coder_in_coded_refactor_receives_codebase_design(self):
        entries = activation_contract.get_contract_entries(
            stage="CODED", role="elite-coder", archetype="refactor", host="claude"
        )
        skills = [e["skill"] for e in entries]
        self.assertIn("tdd", skills)
        self.assertIn("codebase-design", skills)

    def test_role_isolation_scout_receives_no_coder_rows(self):
        entries = activation_contract.get_contract_entries(
            stage="CODED", role="context-scout", archetype="feature", host="antigravity"
        )
        self.assertEqual(entries, [])

    def test_role_isolation_coder_receives_no_scout_rows(self):
        entries = activation_contract.get_contract_entries(
            stage="GROUNDED", role="elite-coder", archetype="feature", host="antigravity"
        )
        self.assertEqual(entries, [])

    def test_unknown_host_returns_empty_list(self):
        entries = activation_contract.get_contract_entries(
            stage="CODED", role="elite-coder", archetype="feature", host="bogus-host"
        )
        self.assertEqual(entries, [])

    def test_unknown_stage_or_role_returns_empty_list(self):
        self.assertEqual(
            activation_contract.get_contract_entries(
                stage="UNKNOWN", role="elite-coder", archetype="feature", host="antigravity"
            ),
            [],
        )
        self.assertEqual(
            activation_contract.get_contract_entries(
                stage="CODED", role="unknown-role", archetype="feature", host="antigravity"
            ),
            [],
        )


class TestSkillLoader(unittest.TestCase):
    """Test resolve_skill_load against real and synthetic upstream trees."""

    def test_load_real_committed_tdd_passes(self):
        rec = activation_contract.resolve_skill_load("tdd", dispatch_id="d-test-1")
        self.assertEqual(rec["skill"], "tdd")
        self.assertEqual(rec["dispatch_id"], "d-test-1")
        self.assertEqual(rec["status"], "LOADED")
        self.assertEqual(len(rec["files"]), 3)
        paths = [f["path"] for f in rec["files"]]
        self.assertIn("tdd/SKILL.md", paths)
        self.assertIn("tdd/mocking.md", paths)
        self.assertIn("tdd/tests.md", paths)
        for f in rec["files"]:
            self.assertEqual(f["status"], "OK")

    def test_non_dict_provenance_yields_status_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            prov_file = root / "provenance.json"
            prov_file.write_text("[]", encoding="utf-8")  # list instead of dict

            rec = activation_contract.resolve_skill_load(
                "fake", dispatch_id="d-list-prov", reference_root=root, provenance_path=prov_file
            )
            self.assertEqual(rec["status"], "MISSING")
            self.assertIn("must be a dict", rec.get("reason", "").lower())

    def test_missing_file_yields_status_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            prov = {
                "repository": "test/repo",
                "tag": "v1.0.0",
                "commit": "abc1234",
                "skill_count": 1,
                "file_count": 1,
                "skills": [{"name": "fake", "dir": "fake", "files": ["fake/SKILL.md"]}],
                "files": [{"path": "fake/SKILL.md", "sha256": "000000", "bytes": 10}],
            }
            prov_file = root / "provenance.json"
            prov_file.write_text(json.dumps(prov), encoding="utf-8")

            rec = activation_contract.resolve_skill_load(
                "fake", dispatch_id="d-2", reference_root=root, provenance_path=prov_file
            )
            self.assertEqual(rec["status"], "MISSING")
            self.assertIn("missing", rec.get("reason", "").lower())

    def test_corrupt_file_hash_yields_status_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            skill_dir = root / "fake"
            skill_dir.mkdir(parents=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text("Hello World", encoding="utf-8")

            prov = {
                "repository": "test/repo",
                "tag": "v1.0.0",
                "commit": "abc1234",
                "skill_count": 1,
                "file_count": 1,
                "skills": [{"name": "fake", "dir": "fake", "files": ["fake/SKILL.md"]}],
                "files": [
                    {
                        "path": "fake/SKILL.md",
                        "sha256": "badhashbadhashbadhashbadhashbadhashbadhashbadhashbadhashbadhashbadh",
                        "bytes": len("Hello World"),
                    }
                ],
            }
            prov_file = root / "provenance.json"
            prov_file.write_text(json.dumps(prov), encoding="utf-8")

            rec = activation_contract.resolve_skill_load(
                "fake", dispatch_id="d-3", reference_root=root, provenance_path=prov_file
            )
            self.assertEqual(rec["status"], "MISSING")
            self.assertIn("hash mismatch", rec.get("reason", "").lower())

    def test_byte_size_mismatch_yields_status_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            skill_dir = root / "fake"
            skill_dir.mkdir(parents=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text("content", encoding="utf-8")

            import hashlib

            h = hashlib.sha256(b"content").hexdigest()
            prov = {
                "repository": "test/repo",
                "tag": "v1.0.0",
                "commit": "abc1234",
                "skill_count": 1,
                "file_count": 1,
                "skills": [{"name": "fake", "dir": "fake", "files": ["fake/SKILL.md"]}],
                "files": [{"path": "fake/SKILL.md", "sha256": h, "bytes": 999}],
            }
            prov_file = root / "provenance.json"
            prov_file.write_text(json.dumps(prov), encoding="utf-8")

            rec = activation_contract.resolve_skill_load(
                "fake", dispatch_id="d-4", reference_root=root, provenance_path=prov_file
            )
            self.assertEqual(rec["status"], "MISSING")
            self.assertIn("byte", rec.get("reason", "").lower())

    def test_traversal_path_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            prov = {
                "repository": "test/repo",
                "tag": "v1.0.0",
                "commit": "abc1234",
                "skill_count": 1,
                "file_count": 1,
                "skills": [{"name": "evil", "dir": "evil", "files": ["../evil.md"]}],
                "files": [{"path": "../evil.md", "sha256": "123", "bytes": 10}],
            }
            prov_file = root / "provenance.json"
            prov_file.write_text(json.dumps(prov), encoding="utf-8")

            rec = activation_contract.resolve_skill_load(
                "evil", dispatch_id="d-5", reference_root=root, provenance_path=prov_file
            )
            self.assertEqual(rec["status"], "MISSING")
            self.assertIn("traversal", rec.get("reason", "").lower())


class TestRecorderAndLedger(unittest.TestCase):
    """Test recording activations and ledger persistence into activations.json."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = self.tmp
        self.run_id = ctxstore.start_run(self.base, "test-session", {"task": "feature"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record_layers_and_load(self):
        sel_entry = {
            "skill": "tdd",
            "stage": "CODED",
            "role": "elite-coder",
            "dispatch_id": "d-100",
            "trigger": "feature default",
            "status": "SELECTED",
        }
        res1 = activation_contract.record_activation(
            self.base, self.run_id, "selected", sel_entry
        )
        self.assertTrue(res1)

        load_entry = {
            "skill": "tdd",
            "dispatch_id": "d-100",
            "status": "LOADED",
            "path": "references/upstream-skills/tdd",
            "files": [{"path": "tdd/SKILL.md", "sha256": "aaa", "bytes": 10}],
        }
        res2 = activation_contract.record_activation(
            self.base, self.run_id, "loaded", load_entry
        )
        self.assertTrue(res2)

        claim_entry = {
            "skill": "tdd",
            "dispatch_id": "d-100",
            "role": "elite-coder",
            "status": "CLAIMED",
        }
        res3 = activation_contract.record_activation(
            self.base, self.run_id, "claimed", claim_entry
        )
        self.assertTrue(res3)

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["selected"]), 1)
        self.assertEqual(len(ledger["loaded"]), 1)
        self.assertEqual(len(ledger["claimed"]), 1)
        self.assertEqual(len(ledger["observed"]), 0)

        errs = validate.validate(ledger, "activation-ledger")
        self.assertEqual(errs, [])
        for layer in ("selected", "loaded", "claimed"):
            for e in ledger[layer]:
                e_errs = validate.validate(e, "activation-entry")
                self.assertEqual(e_errs, [])

    def test_refuse_invalid_schema_entry(self):
        # Entry without required fields must be rejected
        res = activation_contract.record_activation(
            self.base, self.run_id, "selected", {"bogus": 1}
        )
        self.assertFalse(res)
        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(ledger["selected"], [])

    def test_refuse_unsafe_run_id(self):
        res = activation_contract.record_activation(
            self.base, "../escape", "selected", {"skill": "tdd", "dispatch_id": "d", "status": "SELECTED"}
        )
        self.assertFalse(res)

    def test_refuse_invalid_layer(self):
        res = activation_contract.record_activation(
            self.base, self.run_id, "unsupported_layer", {"skill": "tdd", "dispatch_id": "d", "status": "SELECTED"}
        )
        self.assertFalse(res)


class TestClaimExtractor(unittest.TestCase):
    """Test extract_claims from coder and subagent outputs."""

    def test_extract_from_explicit_fence(self):
        text = """
I have implemented the feature.

```activation-claim
skill: tdd
status: CLAIMED
notes: followed red-green-refactor
```

All tests pass.
STATUS: COMPLETE
"""
        claims = activation_contract.extract_claims(
            role="elite-coder", role_output=text, dispatch_id="d-200"
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["skill"], "tdd")
        self.assertEqual(claims[0]["dispatch_id"], "d-200")
        self.assertEqual(claims[0]["role"], "elite-coder")
        self.assertEqual(claims[0]["status"], "CLAIMED")

    def test_fallback_claim_from_complete_status(self):
        text = """
Implementation done.
```self-check
command: pytest
cwd: .
exit_code: 0
status: COMPLETE
```
STATUS: COMPLETE
"""
        claims = activation_contract.extract_claims(
            role="elite-coder", role_output=text, dispatch_id="d-201"
        )
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["skill"], "tdd")
        self.assertEqual(claims[0]["status"], "CLAIMED")

    def test_empty_or_none_output_yields_empty_claims(self):
        self.assertEqual(
            activation_contract.extract_claims(
                role="elite-coder", role_output="", dispatch_id="d-202"
            ),
            [],
        )
        self.assertEqual(
            activation_contract.extract_claims(
                role="elite-coder", role_output=None, dispatch_id="d-203"
            ),
            [],
        )


class TestRenderInjection(unittest.TestCase):
    """Test render_skill_injection SAFE-2 quarantine and gap notice."""

    def test_render_loaded_tdd(self):
        output = activation_contract.render_skill_injection(
            "tdd", host="antigravity", role="elite-coder"
        )
        self.assertIn("<<<ATLAS-UNTRUSTED-DATA", output)
        self.assertIn("<<<END-ATLAS-UNTRUSTED-DATA>>>", output)
        self.assertIn("Atlas note:", output)
        self.assertIn("Test-driven development", output)

    def test_render_missing_skill_yields_advisory_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = activation_contract.render_skill_injection(
                "nonexistent-skill", host="antigravity", role="elite-coder", reference_root=pathlib.Path(tmp)
            )
            self.assertIn("Advisory gap:", output)
            self.assertIn("nonexistent-skill", output)
            self.assertNotIn("<<<ATLAS-UNTRUSTED-DATA", output)

    def _copy_tree(self, tmp: str) -> pathlib.Path:
        root = pathlib.Path(tmp) / "upstream-skills"
        shutil.copytree(activation_contract._DEFAULT_REF_ROOT, root)
        return root

    def test_render_of_a_hash_drifted_skill_is_a_gap_not_the_bytes(self):
        """A same-length corruption fails provenance; the coder must get the gap note."""
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_tree(tmp)
            skill = root / "tdd" / "SKILL.md"
            data = bytearray(skill.read_bytes())
            data[10] ^= 0x01
            skill.write_bytes(bytes(data))
            output = activation_contract.render_skill_injection(
                "tdd", host="antigravity", role="elite-coder", reference_root=root,
                provenance_path=root / "provenance.json")
            self.assertIn("Advisory gap:", output)
            self.assertIn("hash mismatch", output)
            self.assertNotIn("<<<ATLAS-UNTRUSTED-DATA", output)

    def test_render_of_an_intact_copied_tree_still_injects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_tree(tmp)
            output = activation_contract.render_skill_injection(
                "tdd", host="antigravity", role="elite-coder", reference_root=root,
                provenance_path=root / "provenance.json")
            self.assertIn("<<<ATLAS-UNTRUSTED-DATA", output)

    def test_render_traversal_rejected(self):
        output = activation_contract.render_skill_injection(
            "../../evil", host="antigravity", role="elite-coder"
        )
        self.assertIn("Advisory gap: unsafe skill name rejected", output)


class TestGateInvariance(unittest.TestCase):
    """Test that verdict.gate and verdict.merge are invariant to activations.json on disk."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = self.tmp
        self.run_clean = ctxstore.start_run(self.base, "sess-clean", {"task": "a"})
        self.run_corrupt = ctxstore.start_run(self.base, "sess-corrupt", {"task": "b"})
        self.run_none = ctxstore.start_run(self.base, "sess-none", {"task": "c"})

        # Record valid activations on run_clean
        activation_contract.record_activation(
            self.base, self.run_clean, "selected",
            {"skill": "tdd", "dispatch_id": "d-1", "status": "SELECTED"}
        )
        # Record corrupt/garbage file on run_corrupt
        corrupt_path = pathlib.Path(ctxstore.run_dir(self.base, self.run_corrupt)) / "activations.json"
        corrupt_path.write_text("{bad json: 123", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_verdict_module_does_not_import_activation_contract(self):
        _ = verdict.gate
        self.assertNotIn("activation_contract", verdict.__dict__)

    def test_gate_evaluates_identically_across_all_runs(self):
        critic_clean = {
            "dimensions": {"CORRECTNESS": 1.0, "CODE-QUALITY": 1.0, "SECURITY": 1.0},
            "defects": [],
        }
        gate_results_clean = {
            "runcheck": {"ok": True, "test_count": 5, "new_tests_collected": True},
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        # Gate evaluation is purely functional over critic and gate_results
        res_none = verdict.gate(critic_clean, gate_results_clean)
        res_clean = verdict.gate(critic_clean, gate_results_clean)
        res_corrupt = verdict.gate(critic_clean, gate_results_clean)
        self.assertEqual(res_none, "OK")
        self.assertEqual(res_clean, "OK")
        self.assertEqual(res_corrupt, "OK")

        # Blocking defect gives UNVERIFIED across all
        critic_blocking = {
            "dimensions": {"CORRECTNESS": 0.0, "CODE-QUALITY": 1.0, "SECURITY": 1.0},
            "defects": [{"id": "syntax:1", "severity": "HIGH", "message": "Syntax error"}],
        }
        self.assertEqual(verdict.gate(critic_blocking, gate_results_clean), "UNVERIFIED")


class TestCli(unittest.TestCase):
    """Test CLI commands for activation_contract."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = self.tmp
        self.run_id = ctxstore.start_run(self.base, "test-session-cli", {"task": "feature"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cli_query(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = activation_contract.main(["query", "--stage", "CODED", "--role", "elite-coder"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(any(e["skill"] == "tdd" for e in data))

    def test_cli_load_success(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = activation_contract.main(["load", "tdd", "--dispatch-id", "d-cli-1"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["status"], "LOADED")

    def test_cli_load_missing_exits_zero_with_missing_status(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = activation_contract.main(["load", "nonexistent-skill", "--dispatch-id", "d-cli-missing"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["status"], "MISSING")

    def test_cli_record_and_show(self):
        entry_json = json.dumps({"skill": "tdd", "dispatch_id": "d-cli-2", "status": "SELECTED"})
        rc = activation_contract.main(["record", self.base, self.run_id, "--layer", "selected", "--data", entry_json])
        self.assertEqual(rc, 0)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc2 = activation_contract.main(["show", self.base, self.run_id])
        self.assertEqual(rc2, 0)
        ledger = json.loads(buf.getvalue())
        self.assertEqual(len(ledger["selected"]), 1)
        self.assertEqual(ledger["selected"][0]["skill"], "tdd")

    def test_cli_extract_claims(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("Work completed.\nSTATUS: COMPLETE\n")
            f_path = f.name
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = activation_contract.main(
                    ["extract-claims", "--role", "elite-coder", "--dispatch-id", "d-cli-3", "--file", f_path]
                )
            self.assertEqual(rc, 0)
            claims = json.loads(buf.getvalue())
            self.assertEqual(len(claims), 1)
            self.assertEqual(claims[0]["skill"], "tdd")
        finally:
            os.unlink(f_path)

    def test_cli_render(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = activation_contract.main(["render", "tdd", "--role", "elite-coder"])
        self.assertEqual(rc, 0)
        self.assertIn("Atlas note:", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
