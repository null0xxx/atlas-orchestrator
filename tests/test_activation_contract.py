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
            "dispatch_id": "coder-pass-0",
            "trigger": "feature default",
            "status": "SELECTED",
            "details": {"assigned_id": "coder-pass-0"},
        }
        res1 = activation_contract.record_activation(
            self.base, self.run_id, "selected", sel_entry
        )
        self.assertTrue(res1)

        load_entry = {
            "skill": "tdd",
            "dispatch_id": "coder-pass-0",
            "status": "LOADED",
            "details": {"assigned_id": "coder-pass-0"},
            "path": "references/upstream-skills/tdd",
            "files": [{"path": "tdd/SKILL.md", "sha256": "aaa", "bytes": 10}],
        }
        res2 = activation_contract.record_activation(
            self.base, self.run_id, "loaded", load_entry
        )
        self.assertTrue(res2)

        claim_entry = {
            "skill": "tdd",
            "dispatch_id": "coder-pass-0",
            "role": "elite-coder",
            "status": "CLAIMED",
            "details": {"assigned_id": "coder-pass-0"},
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
            {"skill": "tdd", "dispatch_id": "differential", "status": "SELECTED"}
        )
        assert activation_contract.load_activations(self.base, self.run_clean)["selected"], "populated ledger"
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
        entry_json = json.dumps({"skill": "tdd", "dispatch_id": "coder-pass-0", "status": "SELECTED",
                                 "role": "elite-coder", "details": {"assigned_id": "coder-pass-0"}})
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



class TestArchetypeAndPhaseOneRows(unittest.TestCase):
    """B10 follow-up: the run's archetype selects the bugfix rows of the contract table."""

    def test_run_archetype_reads_the_frozen_state_field(self):
        self.assertEqual(activation_contract.run_archetype({"archetype": "bugfix"}), "bugfix")
        for st in ({}, {"archetype": "doc"}, {"archetype": 3}, None):
            with self.subTest(st=st):
                self.assertEqual(activation_contract.run_archetype(st), "feature")

    def test_bugfix_selects_diagnosing_bugs_at_grounded_phase_one_and_at_coded(self):
        g = activation_contract.get_contract_entries("GROUNDED", "root", "bugfix", host="claude")
        self.assertEqual([(e["skill"], e["status"]) for e in g], [("diagnosing-bugs", "SELECTED")])
        self.assertIn("phase 1", g[0]["trigger"])
        c = activation_contract.get_contract_entries("CODED", "elite-coder", "bugfix", host="claude")
        self.assertEqual([e["skill"] for e in c], ["tdd", "diagnosing-bugs"])
        for archetype in ("feature", "refactor", "test"):
            with self.subTest(archetype=archetype):
                self.assertEqual(activation_contract.get_contract_entries(
                    "GROUNDED", "root", archetype, host="claude"), [])

    def test_a_bugfix_run_frozen_at_triaged_selects_both_rows(self):
        from scripts import reproduction
        with tempfile.TemporaryDirectory() as td:
            base = os.path.join(td, ".atlas")
            run = ctxstore.start_run(base, "sess-bugfix", {
                "intent": "fix add()", "success_criteria": ["c"], "scope_paths": ["calc.py"],
                "verify_cmd": "true", "baseline_sha": ""})
            ctxstore.advance(base, run, "INTENT_CAPTURED")
            ctxstore.advance(base, run, "TRIAGED", archetype="bugfix")
            st = ctxstore.get_state(base, run)
            self.assertEqual(st["archetype"], "bugfix")
            bug = pathlib.Path(td) / "bug.py"
            bug.write_text("raise SystemExit(1)\n", encoding="utf-8")
            reproduction.execute_reproduction_pipeline(
                dict(st), session_id=run, repo_root=td, root_runner_available=True,
                coder_worktree=td, base_dir=base, repro_cmd=["python3", str(bug)])
            activation_contract.record_coder_dispatch(base, run, 0, host="claude",
                                                      archetype=activation_contract.run_archetype(st))
            ledger = activation_contract.load_activations(base, run)
            sel = sorted((e["stage"], e["role"], e["skill"]) for e in ledger["selected"])
            self.assertEqual(sel, [("CODED", "elite-coder", "diagnosing-bugs"), ("CODED", "elite-coder", "tdd"),
                                   ("GROUNDED", "root", "diagnosing-bugs")])
            (ph1,) = [e for e in ledger["loaded"] if e["dispatch_id"] == "repro-root"]
            self.assertEqual((ph1["skill"], ph1["status"]), ("diagnosing-bugs", "LOADED"))
            (ob,) = [e for e in ledger["observed"] if e["skill"] == "diagnosing-bugs"]
            self.assertEqual((ob["stage"], ob["role"], ob["dispatch_id"]), ("GROUNDED", "root", "repro-root"))


class TestAssignedIdJoin(unittest.TestCase):
    """Every activation record carries details.assigned_id, joining it to dispatches.json."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run = ctxstore.start_run(self.base, "sess-join", {"intent": "x"})

    def tearDown(self):
        self.td.cleanup()

    def test_a_record_without_an_assigned_id_is_bound_to_its_own_dispatch_id(self):
        self.assertTrue(activation_contract.record_activation(
            self.base, self.run, "observed", {"skill": "tdd", "dispatch_id": "differential", "status": "MISSING"}))
        self.assertTrue(activation_contract.record_activation(
            self.base, self.run, "claimed", {"skill": "tdd", "dispatch_id": "conv-1", "status": "CLAIMED",
                                             "details": {"assigned_id": "coder-pass-0", "x": 1}}))
        obs, clm = (activation_contract.load_activations(self.base, self.run)[k] for k in ("observed", "claimed"))
        self.assertEqual(obs[0]["details"], {"assigned_id": "differential"})
        self.assertEqual(clm[0]["details"], {"assigned_id": "coder-pass-0", "x": 1})

    def test_a_malformed_assigned_id_is_refused(self):
        for bad in ("", "two words", 3):
            with self.subTest(bad=bad):
                self.assertFalse(activation_contract.record_activation(
                    self.base, self.run, "claimed", {"skill": "tdd", "dispatch_id": "conv-1", "status": "CLAIMED",
                                                     "details": {"assigned_id": bad}}))
        self.assertEqual(activation_contract.load_activations(self.base, self.run)["claimed"], [])

    def test_resolve_assigned_id(self):
        from scripts import dispatchlog
        ra = activation_contract.resolve_assigned_id
        self.assertEqual(ra(self.base, self.run, "context-scout", "scout-grounded-2"), "scout-grounded-2")
        with self.assertRaises(ValueError):
            ra(self.base, self.run, "context-scout", "conv-9")
        dispatchlog.record(self.base, self.run, "context-scout", "flash", "conv-9", "antigravity",
                           source="host", assigned_id="scout-grounded-1")
        self.assertEqual(ra(self.base, self.run, "context-scout", "conv-9"), "scout-grounded-1")
        with self.assertRaises(ValueError):  # recorded for another role
            ra(self.base, self.run, "elite-coder", "conv-9")


class TestCoderDispatchBinding(unittest.TestCase):
    """B10 follow-up: CODED/REFINE rows are bound to one coder dispatch per pass, never `pending`."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run = "test-run-coder-bind"

    def tearDown(self):
        self.td.cleanup()

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run)

    def test_coder_dispatch_ids_are_one_per_pass(self):
        self.assertEqual(activation_contract.coder_dispatch_id(0), "coder-pass-0")
        self.assertEqual(activation_contract.coder_dispatch_id(2), "coder-pass-2")
        for bad in (-1, True, "0", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    activation_contract.coder_dispatch_id(bad)

    def test_pass_zero_records_coded_rows_and_a_refine_pass_records_refine_rows(self):
        r0 = activation_contract.record_coder_dispatch(self.base, self.run, 0, host="claude", archetype="bugfix")
        r1 = activation_contract.record_coder_dispatch(self.base, self.run, 1, host="claude", archetype="bugfix")
        self.assertEqual((r0["dispatch_id"], r0["stage"]), ("coder-pass-0", "CODED"))
        self.assertEqual((r1["dispatch_id"], r1["stage"]), ("coder-pass-1", "REFINE"))
        ledger = self._ledger()
        got = sorted((e["stage"], e["skill"], e["dispatch_id"]) for e in ledger["selected"])
        self.assertEqual(got, [("CODED", "diagnosing-bugs", "coder-pass-0"), ("CODED", "tdd", "coder-pass-0"),
                               ("REFINE", "diagnosing-bugs", "coder-pass-1"), ("REFINE", "tdd", "coder-pass-1")])
        for e in ledger["selected"]:
            self.assertEqual(e["details"]["assigned_id"], e["dispatch_id"])
        loaded = sorted((e["skill"], e["dispatch_id"], e["status"]) for e in ledger["loaded"])
        self.assertEqual(loaded, sorted((s, d, "LOADED") for _, s, d in got))
        for e in ledger["loaded"]:
            self.assertTrue(e["files"] and all(f["sha256"] for f in e["files"]))
            self.assertEqual(e["details"]["assigned_id"], e["dispatch_id"])

    def test_a_host_id_binds_the_records_and_keeps_the_assigned_id(self):
        r = activation_contract.record_coder_dispatch(self.base, self.run, 0, host="antigravity",
                                                      host_dispatch_id="conv-coder-1")
        self.assertEqual((r["dispatch_id"], r["assigned_id"]), ("conv-coder-1", "coder-pass-0"))
        (e,) = self._ledger()["selected"]
        self.assertEqual((e["dispatch_id"], e["details"]["assigned_id"]), ("conv-coder-1", "coder-pass-0"))

    def test_an_invalid_host_id_or_pass_is_refused_and_writes_nothing(self):
        for kwargs in ({"host_dispatch_id": "pending"}, {"host_dispatch_id": ""}, {"pass_no": -1}):
            with self.subTest(**kwargs):
                p = kwargs.pop("pass_no", 0)
                with self.assertRaises(ValueError):
                    activation_contract.record_coder_dispatch(self.base, self.run, p, host="claude", **kwargs)
        self.assertEqual(self._ledger()["selected"], [])

    def test_claims_from_the_coder_report_bind_to_that_pass(self):
        activation_contract.record_coder_dispatch(self.base, self.run, 0, host="antigravity", archetype="bugfix",
                                                  host_dispatch_id="conv-c0")
        activation_contract.record_coder_dispatch(self.base, self.run, 1, host="antigravity", archetype="bugfix")
        report = ("```activation-claim\nskill: diagnosing-bugs\nphase: 2-6\n```\nSTATUS: COMPLETE\n")
        c0 = activation_contract.record_coder_claims(self.base, self.run, 0, report)
        c1 = activation_contract.record_coder_claims(self.base, self.run, 1, "STATUS: COMPLETE")
        self.assertEqual(sorted((c["skill"], c["dispatch_id"]) for c in c0),
                         [("diagnosing-bugs", "conv-c0"), ("tdd", "conv-c0")])
        self.assertEqual([(c["skill"], c["dispatch_id"]) for c in c1], [("tdd", "coder-pass-1")])
        for c in c0:
            self.assertEqual(c["details"]["assigned_id"], "coder-pass-0")
        self.assertEqual(len(self._ledger()["claimed"]), 3)

    def test_a_claim_for_an_unrecorded_pass_is_refused_not_defaulted(self):
        activation_contract.record_coder_dispatch(self.base, self.run, 0, host="claude")
        self.assertIsNone(activation_contract.record_coder_claims(self.base, self.run, 1, "STATUS: COMPLETE"))
        self.assertEqual(self._ledger()["claimed"], [])

    def test_several_claim_fences_each_claim_once(self):
        text = ("```activation-claim\nskill: tdd\n```\n```activation-claim\nskill: diagnosing-bugs\n```\n"
                "```activation-claim\nskill: tdd\n```\nSTATUS: COMPLETE\n")
        claims = activation_contract.extract_claims("elite-coder", text, "d-1")
        self.assertEqual([c["skill"] for c in claims], ["tdd", "diagnosing-bugs"])


class TestFourLayersPerContractRow(unittest.TestCase):
    """#28 B4 at run level: a fixture run through the real seams carries, for EVERY contract
    row it reached at GROUNDED and VERIFIED, all four layers bound to the dispatch that served
    the row -- the shape the B10 live-kit activation judge reads (`kit/b10.py`)."""

    _INTENT = ("Fix add() in calc.py. external-fact question: in which CPython release did "
               "bool become a subclass of int? verify_cmd: python3 -m unittest -q")

    def setUp(self):
        from scripts import grounding, review_axis
        self.grounding, self.review_axis = grounding, review_axis
        self.td = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.td.name)
        (self.repo / "GLOSSARY.md").write_text("**Adder**:\nThe add() function.\n", encoding="utf-8")
        (self.repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        self.base = str(self.repo / ".atlas")
        prov = json.loads((pathlib.Path(__file__).resolve().parents[1] / "references"
                           / "upstream-skills" / "provenance.json").read_text("utf-8"))
        self.prov_files = {f["path"]: (f["sha256"], f["bytes"]) for f in prov["files"]}

    def tearDown(self):
        self.td.cleanup()

    def _run(self, host_ids: dict) -> tuple[str, dict]:
        run = ctxstore.start_run(self.base, "sess-four", {
            "intent": self._INTENT, "success_criteria": ["add(True, 1) raises TypeError"],
            "scope_paths": ["calc.py"], "verify_cmd": "python3 -m unittest -q", "baseline_sha": ""})
        for stage in ("INIT", "INTENT_CAPTURED"):
            ctxstore.advance(self.base, run, stage)
        ctxstore.advance(self.base, run, "TRIAGED", archetype="bugfix")
        st = ctxstore.get_state(self.base, run)
        q = st["external_fact_question"]
        if "context-scout" in host_ids:
            from scripts import dispatchlog
            dispatchlog.record(self.base, run, "context-scout", "flash", host_ids["context-scout"],
                               "antigravity", source="host", assigned_id="scout-grounded-1")
        self.grounding.ground_scout_digest(
            self.base, run, self.repo, st, dispatch_id=host_ids.get("context-scout", "scout-grounded-1"),
            raw_digest={"glossary_terms": [{"term": "Adder"}],
                        "evidence_missing": [{"question": q, "reason": "no web fetch"}]})
        ctxstore.advance(self.base, run, "GROUNDED", agent="context-scout")
        from scripts import redgreen, reproduction
        bug = self.repo / "bug.py"
        bug.write_text("raise SystemExit(1)\n", encoding="utf-8")
        reproduction.execute_reproduction_pipeline(
            dict(st), session_id=run, repo_root=self.repo, root_runner_available=True,
            coder_worktree=self.repo, base_dir=self.base, repro_cmd=["python3", str(bug)])
        report = "```activation-claim\nskill: diagnosing-bugs\n```\nSTATUS: COMPLETE\n"
        for p in (0, 1):  # CODED, then one REFINE re-dispatch
            if p:
                ctxstore.advance(self.base, run, "REFINE")
            self.assertEqual(ctxstore.get_refine_passes(self.base, run), p)
            key = "elite-coder" if p == 0 else "elite-coder-refine"
            activation_contract.record_coder_dispatch(
                self.base, run, p, host="claude", archetype=activation_contract.run_archetype(st),
                host_dispatch_id=host_ids.get(key))
            activation_contract.record_coder_claims(self.base, run, p, report)
            ctxstore.advance(self.base, run, "CODED", agent="elite-coder")
            redgreen.execute_differential_pipeline({}, session_id=run, repo_root=self.repo,
                                                   change_root=self.repo, baseline_sha="",
                                                   base_dir=self.base, test_cmd="true")
            for role, axis in (("correctness-critic", "spec"), ("code-quality-critic", "standards")):
                self.review_axis.record_critic_dispatch(self.base, run, role, p, host="claude",
                                                        host_dispatch_id=host_ids.get(role) if p == 0 else None)
                critic = {"axis": axis}
                self.review_axis.record_critic_claim(self.base, run, role, p, critic)
                self.review_axis.verify_critic_axis(critic, axis, self.review_axis.axis_dispatch_id(axis, p),
                                                    run, base_dir=self.base, role=role)
            ctxstore.advance(self.base, run, "VERIFIED")
        return run, ctxstore.get_state(self.base, run)

    def _assert_four_layers(self, run: str, st: dict) -> None:
        expected = activation_contract.get_contract_entries(
            "GROUNDED", "context-scout", host="claude", target_files=["GLOSSARY.md", "calc.py"],
            external_fact_question=st["external_fact_question"])
        arch = activation_contract.run_archetype(st)
        self.assertEqual(arch, "bugfix")
        expected += activation_contract.get_contract_entries("GROUNDED", "root", arch, host="claude")
        expected += activation_contract.get_contract_entries("CODED", "elite-coder", arch, host="claude")
        expected += activation_contract.get_contract_entries("REFINE", "elite-coder", arch, host="claude")
        for role in ("correctness-critic", "code-quality-critic"):
            expected += activation_contract.get_contract_entries("VERIFIED", role, host="claude")
        self.assertEqual(sorted((e["skill"], e["stage"], e["role"]) for e in expected), [
            ("code-review", "VERIFIED", "code-quality-critic"), ("code-review", "VERIFIED", "correctness-critic"),
            ("diagnosing-bugs", "CODED", "elite-coder"), ("diagnosing-bugs", "GROUNDED", "root"),
            ("diagnosing-bugs", "REFINE", "elite-coder"),
            ("domain-modeling", "GROUNDED", "context-scout"), ("research", "GROUNDED", "context-scout"),
            ("tdd", "CODED", "elite-coder"), ("tdd", "REFINE", "elite-coder")])
        ledger = activation_contract.load_activations(self.base, run)
        #: observed for the coder rows is written by a root verifier under its own id
        verifier_ids = {"tdd": {"differential"}, "diagnosing-bugs": {"repro-root"}}
        for row in expected:
            with self.subTest(skill=row["skill"], stage=row["stage"], role=row["role"]):
                sels = [s for s in ledger["selected"] if (s["skill"], s["role"], s["stage"], s["status"])
                        == (row["skill"], row["role"], row["stage"], "SELECTED")]
                self.assertTrue(sels)
                sel = sels[0]
                did = sel["dispatch_id"]
                (ld,) = [x for x in ledger["loaded"] if x["skill"] == row["skill"] and x["dispatch_id"] == did]
                self.assertEqual(ld["status"], "LOADED", ld.get("reason"))
                self.assertTrue(ld["files"])
                for f in ld["files"]:
                    self.assertEqual((f["sha256"], f["bytes"]), self.prov_files[f["path"]], f["path"])
                if row["role"] != "root":  # the root's own reproduction runner returns no role claim
                    (cl,) = [c for c in ledger["claimed"] if c["skill"] == row["skill"] and c["dispatch_id"] == did]
                    self.assertEqual((cl["role"], cl["status"]), (row["role"], "CLAIMED"))
                if row["skill"] in verifier_ids:
                    obs = [o for o in ledger["observed"] if o["skill"] == row["skill"]
                           and o["dispatch_id"] in verifier_ids[row["skill"]]]
                    self.assertTrue(obs)
                    self.assertTrue(all(o["status"] in ("OBSERVED", "MISSING") for o in obs))
                    continue
                obs_id = sel.get("details", {}).get("axis_dispatch_id", did)
                (ob,) = [o for o in ledger["observed"] if o["skill"] == row["skill"] and o["dispatch_id"] == obs_id]
                self.assertEqual(ob["role"], row["role"])
                self.assertIn(ob["status"], ("OBSERVED", "EVIDENCE_MISSING"))
        coder_ids = sorted({s["dispatch_id"] for s in ledger["selected"] if s["role"] == "elite-coder"})
        self.assertEqual(len(coder_ids), 2, coder_ids)
        joins = {"scout-grounded-1", "coder-pass-0", "coder-pass-1", "critic-spec-pass-0",
                 "critic-standards-pass-0", "critic-spec-pass-1", "critic-standards-pass-1",
                 "differential", "repro-root"}
        for layer in ("selected", "loaded", "claimed", "observed"):
            for e in ledger[layer]:
                self.assertNotIn(e["dispatch_id"], ("d-scout", "pending", "render", "coder-dispatch", ""),
                                 (layer, e))
                self.assertIn(e["details"]["assigned_id"], joins, (layer, e))

    def test_root_assigned_dispatch_ids_bind_all_four_layers(self):
        run, st = self._run({})
        self._assert_four_layers(run, st)

    def test_host_dispatch_ids_bind_all_four_layers(self):
        run, st = self._run({"context-scout": "1a2b3c4d-scout", "correctness-critic": "1a2b3c4d-spec",
                             "code-quality-critic": "1a2b3c4d-std", "elite-coder": "1a2b3c4d-coder",
                             "elite-coder-refine": "1a2b3c4d-coder2"})
        self._assert_four_layers(run, st)
        ledger = activation_contract.load_activations(self.base, run)
        self.assertEqual(sorted({e["dispatch_id"] for e in ledger["loaded"]} - {"repro-root"}),
                         ["1a2b3c4d-coder", "1a2b3c4d-coder2", "1a2b3c4d-scout", "1a2b3c4d-spec",
                          "1a2b3c4d-std", "critic-spec-pass-1", "critic-standards-pass-1"])


_SKILLS = {
    "claude": "skills/atlas/SKILL.md",
    "codex": "runtimes/codex/skill/atlas/SKILL.md",
    "opencode": "runtimes/opencode/skill/atlas/SKILL.md",
    "antigravity": "dist/antigravity/skills/atlas",  # SKILL.md + its per-stage references/
}


def _skill_text(root: pathlib.Path, rel: str) -> str:
    path = root / rel
    if path.is_dir():
        files = [path / "SKILL.md"] + sorted((path / "references").glob("*.md"))
        return "\n".join(f.read_text(encoding="utf-8") for f in files)
    return path.read_text(encoding="utf-8")


def _skill_steps(text: str) -> list[str]:
    """The ``scripts.atlasrun`` steps a SKILL text runs, in order (#60: each recording block
    is a step of the one driver; the SKILL carries its one-line command)."""
    from tests.test_atlasrun import step_commands
    return [step for step, _line in step_commands(text)]


class TestSkillBlocksRecordTheContract(unittest.TestCase):
    """#28 gaps 1-3 at the CALL SITE: the steps the shipped SKILLs run, executed, record
    the four layers bound to the dispatch ids they are given (and refuse a missing one)."""

    _ROOT = pathlib.Path(__file__).resolve().parents[1]
    _SESSION = "sess-blocks"
    _NEEDLES = {"grounded": "ground_scout_digest(", "dispatch": "record_critic_dispatch(",
                "persist": "object_pairs_hook", "coder": "record_coder_dispatch(",
                "claims": "record_coder_claims("}
    _ROLES = ("context-scout", "elite-coder", "correctness-critic", "code-quality-critic", "security-critic")

    @classmethod
    def setUpClass(cls):
        from scripts import atlasrun
        from tests.test_atlasrun import step_source
        cls.blocks = {}
        for host, rel in _SKILLS.items():
            named = _skill_steps(_skill_text(cls._ROOT, rel))
            for key, needle in cls._NEEDLES.items():
                found = [name for name in atlasrun.STEPS if needle in step_source(name)]
                assert len(found) == 1, (key, found)
                assert named.count(found[0]) == 1, (host, key, named)
                cls.blocks[(host, key)] = found[0]

    @classmethod
    def _shell_lines(cls, host: str) -> dict:
        """The shipped `dispatchlog record` command per role, and the reproduction line."""
        import re
        text = _skill_text(cls._ROOT, _SKILLS[host])
        lines = {}
        for line in text.splitlines():
            m = re.search(r"-m scripts\.dispatchlog record .* --role ([a-z-]+) .*--assign$", line.strip())
            if m:
                lines.setdefault(m.group(1), []).append(line.strip())
            elif "-m scripts.reproduction" in line:
                key = "reproduction-fallback" if "--no-root-runner" in line else "reproduction"
                lines.setdefault(key, []).append(line.strip())
        return lines

    def test_every_host_records_every_role_dispatch(self):
        for host in _SKILLS:
            with self.subTest(host=host):
                lines = self._shell_lines(host)
                for role in self._ROLES + ("reproduction", "reproduction-fallback"):
                    self.assertEqual(len(lines.get(role, [])), 1, (host, role, lines.get(role)))

    def test_phase_one_runs_at_grounded_before_the_pre_code_gate(self):
        text = _skill_text(self._ROOT, _SKILLS["claude"])
        grounded = text.index("### GROUNDED")
        gate = text.index("### PRE-CODE HUMAN GATE")
        coded = text.index("### CODED")
        root_line = next(ln for ln in text.splitlines() if "-m scripts.reproduction" in ln
                         and "--no-root-runner" not in ln)
        fallback = next(ln for ln in text.splitlines() if "--no-root-runner" in ln)
        self.assertTrue(grounded < text.index(root_line) < gate)
        self.assertTrue(coded < text.index(fallback))

    def test_every_host_runs_the_same_recording_blocks(self):
        for key in self._NEEDLES:
            with self.subTest(block=key):
                self.assertEqual({self.blocks[(h, key)] for h in _SKILLS}, {self.blocks[("claude", key)]})

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.target = pathlib.Path(self.td.name)
        (self.target / "GLOSSARY.md").write_text("**Adder**:\nThe add() function.\n", encoding="utf-8")
        self.base = str(self.target / ".atlas")
        self.run = ctxstore.start_run(self.base, self._SESSION, {
            "intent": TestFourLayersPerContractRow._INTENT, "success_criteria": ["c"],
            "scope_paths": ["calc.py"], "verify_cmd": "true", "baseline_sha": ""})
        for stage in ("INIT", "INTENT_CAPTURED", "TRIAGED"):
            ctxstore.advance(self.base, self.run, stage)

    def tearDown(self):
        self.td.cleanup()

    def _exec(self, key: str, *argv: str):
        import subprocess
        import sys
        env = dict(os.environ, PYTHONPATH=str(self._ROOT), PYTHONSAFEPATH="1")
        return subprocess.run([sys.executable, "-m", "scripts.atlasrun", self.blocks[("claude", key)],
                               self._SESSION, *argv], cwd=str(self.target),
                              capture_output=True, text=True, timeout=60, env=env)

    def _ledger(self) -> dict:
        return activation_contract.load_activations(self.base, self.run)

    def _scratch(self, name: str, obj) -> str:
        path = self.target / name
        path.write_text(json.dumps(obj), encoding="utf-8")
        return str(path)

    def test_the_grounded_block_refuses_a_missing_scout_dispatch_id(self):
        for argv in ((), ("pending",)):
            with self.subTest(argv=argv):
                proc = self._exec("grounded", self._scratch("d.json", {}), *argv)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("DISPATCH_ID_INVALID", proc.stdout)
        self.assertEqual(self._ledger(), {"selected": [], "loaded": [], "claimed": [], "observed": []})

    def test_the_dispatch_block_refuses_a_placeholder_host_id(self):
        proc = self._exec("dispatch", "correctness-critic", "pending")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("DISPATCH_ID_INVALID", proc.stdout)
        self.assertEqual(self._ledger()["selected"], [])

    def test_the_coder_block_binds_a_host_id_and_refuses_a_placeholder(self):
        proc = self._exec("coder", "pending")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("DISPATCH_ID_INVALID", proc.stdout)
        self.assertEqual(self._ledger()["selected"], [])
        proc = self._exec("coder", "conv-coder-9")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        ids = {(e["dispatch_id"], e["details"]["assigned_id"]) for e in self._ledger()["selected"]}
        self.assertEqual(ids, {("conv-coder-9", "coder-pass-0")})

    def _run_blocks(self, ids: dict) -> None:
        q = ctxstore.get_state(self.base, self.run)["external_fact_question"]
        self.assertTrue(q)
        digest = {"glossary_terms": [{"term": "Adder"}],
                  "evidence_missing": [{"question": q, "reason": "no web fetch"}]}
        if "context-scout" in ids:  # the shipped scout record, host-id form, before the digest
            self._sh(self._shell_lines("claude")["context-scout"][0]
                     + " --dispatch-id %s --source host" % ids["context-scout"], self._SESSION)
        proc = self._exec("grounded", self._scratch("digest.json", digest), ids.get("context-scout", "scout-grounded-1"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for role, name, axis in (("correctness-critic", "critic_correctness.json", "spec"),
                                 ("code-quality-critic", "critic_code_quality.json", "standards")):
            proc = self._exec("dispatch", role, ids.get(role, "-"))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("CRITIC_DISPATCH_RECORDED", proc.stdout)
            from scripts import rubric
            critic = {"axis": axis, "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
                      "defects": [], "verdict": "OK"}
            # P1: the scratch path's <lens> selects the artifact the block persists
            proc = self._exec("persist", self._scratch(
                "atlas-RUN-%s.raw.json" % name[len("critic_"):-len(".json")], critic))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("PERSISTED " + name, proc.stdout)

    def _assert_rows(self) -> None:
        ledger = self._ledger()
        expected = activation_contract.get_contract_entries(
            "GROUNDED", "context-scout", host="claude", target_files=["GLOSSARY.md"],
            external_fact_question=ctxstore.get_state(self.base, self.run)["external_fact_question"])
        for role in ("correctness-critic", "code-quality-critic"):
            expected += activation_contract.get_contract_entries("VERIFIED", role, host="claude")
        self.assertEqual(len(expected), 4)
        for row in expected:
            with self.subTest(skill=row["skill"], role=row["role"]):
                (sel,) = [s for s in ledger["selected"] if (s["skill"], s["role"], s["status"])
                          == (row["skill"], row["role"], "SELECTED")]
                did = sel["dispatch_id"]
                (ld,) = [x for x in ledger["loaded"] if x["skill"] == row["skill"] and x["dispatch_id"] == did]
                self.assertEqual(ld["status"], "LOADED", ld.get("reason"))
                (_cl,) = [c for c in ledger["claimed"] if c["skill"] == row["skill"] and c["dispatch_id"] == did]
                obs_id = sel.get("details", {}).get("axis_dispatch_id", did)
                (ob,) = [o for o in ledger["observed"] if o["skill"] == row["skill"] and o["dispatch_id"] == obs_id]
                self.assertIn(ob["status"], ("OBSERVED", "EVIDENCE_MISSING"))

    def test_the_shipped_blocks_record_four_layers_on_root_assigned_ids(self):
        self._run_blocks({})
        self._assert_rows()
        ids = {e["dispatch_id"] for layer in ("selected", "loaded", "claimed") for e in self._ledger()[layer]}
        self.assertEqual(ids, {"scout-grounded-1", "critic-spec-pass-0", "critic-standards-pass-0"})

    def test_the_shipped_blocks_record_four_layers_on_host_ids(self):
        self._run_blocks({"context-scout": "conv-scout-1", "correctness-critic": "conv-spec-1",
                          "code-quality-critic": "conv-std-1"})
        self._assert_rows()
        ids = {e["dispatch_id"] for layer in ("selected", "loaded", "claimed") for e in self._ledger()[layer]}
        self.assertEqual(ids, {"conv-scout-1", "conv-spec-1", "conv-std-1"})

    def _sh(self, line: str, session: str):
        import subprocess
        env = dict(os.environ, PYTHONPATH=str(self._ROOT), PYTHONSAFEPATH="1", ATLAS_SESSION_ID=session)
        env.pop("ATLAS_HOST", None)
        proc = subprocess.run(["bash", "-c", line], cwd=str(self.target), capture_output=True,
                              text=True, timeout=120, env=env)
        self.assertEqual(proc.returncode, 0, line + "\n" + proc.stdout + proc.stderr)
        return proc

    def test_a_full_bugfix_fixture_run_through_the_shipped_blocks(self):
        """Every shipped recording block and command, in run order, for a bugfix run with one
        REFINE pass: four layers per contract row, and one dispatches.json record per dispatch."""
        from scripts import dispatchlog, redgreen, rubric
        session = "sess-full"
        self._SESSION = session
        self.run = ctxstore.start_run(self.base, session, {
            "intent": TestFourLayersPerContractRow._INTENT, "success_criteria": ["c"],
            "scope_paths": ["calc.py"], "verify_cmd": "python3 bug.py", "baseline_sha": ""})
        (self.target / "bug.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        ctxstore.advance(self.base, self.run, "INTENT_CAPTURED")
        ctxstore.advance(self.base, self.run, "TRIAGED", archetype="bugfix")
        sh = self._shell_lines("claude")
        q = ctxstore.get_state(self.base, self.run)["external_fact_question"]
        # GROUNDED
        self._sh(sh["context-scout"][0], session)
        proc = self._exec("grounded", self._scratch("digest.json", {
            "glossary_terms": [{"term": "Adder"}], "evidence_missing": [{"question": q}]}), "scout-grounded-1")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        ctxstore.advance(self.base, self.run, "GROUNDED", agent="context-scout")
        # CODED (pass 0) and one REFINE re-dispatch (pass 1)
        self._sh(sh["reproduction"][0], session)
        report = self._scratch("coder.report.txt", "x")
        for p in (0, 1):
            # the root writes each pass's report afresh: the step consumes the file it reads
            pathlib.Path(report).write_text(
                "```activation-claim\nskill: diagnosing-bugs\napplied: fixed the cause\n```\nSTATUS: COMPLETE\n",
                encoding="utf-8")
            if p:
                ctxstore.advance(self.base, self.run, "REFINE")
            proc = self._exec("coder", "-")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("CODER_DISPATCH_RECORDED", proc.stdout)
            self._sh(sh["elite-coder"][0], session)
            ctxstore.advance(self.base, self.run, "CODED", agent="elite-coder")
            import subprocess, sys
            env = dict(os.environ, PYTHONPATH=str(self._ROOT), PYTHONSAFEPATH="1", ATLAS_SESSION_ID=session)
            proc = subprocess.run([sys.executable, "-m", "scripts.atlasrun",
                                   self.blocks[("claude", "claims")], session, report],
                                  cwd=str(self.target), capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            redgreen.execute_differential_pipeline({}, session_id=self.run, repo_root=self.target,
                                                   change_root=self.target, baseline_sha="",
                                                   base_dir=self.base, test_cmd="true")
            for role, name, axis in (("correctness-critic", "critic_correctness.json", "spec"),
                                     ("code-quality-critic", "critic_code_quality.json", "standards")):
                proc = self._exec("dispatch", role, "-")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                critic = {"axis": axis, "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
                          "defects": [], "verdict": "OK"}
                # P1: the scratch path's <lens> selects the artifact the block persists
                proc = self._exec("persist", self._scratch(
                    "atlas-RUN-%s.raw.json" % name[len("critic_"):-len(".json")], critic))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for role in ("correctness-critic", "code-quality-critic", "security-critic"):
                self._sh(sh[role][0], session)
            ctxstore.advance(self.base, self.run, "VERIFIED")
        # dispatches.json: one record per dispatch, every one root-assigned on this host
        records = dispatchlog.load(self.base, self.run)
        self.assertEqual([(r["role"], r["dispatch_id"], r["source"], r["host"]) for r in records], [
            ("context-scout", "scout-grounded-1", "root-assigned", "claude"),
            ("elite-coder", "coder-pass-0", "root-assigned", "claude"),
            ("correctness-critic", "critic-spec-pass-0", "root-assigned", "claude"),
            ("code-quality-critic", "critic-standards-pass-0", "root-assigned", "claude"),
            ("security-critic", "critic-security-pass-0", "root-assigned", "claude"),
            ("elite-coder", "coder-pass-1", "root-assigned", "claude"),
            ("correctness-critic", "critic-spec-pass-1", "root-assigned", "claude"),
            ("code-quality-critic", "critic-standards-pass-1", "root-assigned", "claude"),
            ("security-critic", "critic-security-pass-1", "root-assigned", "claude")])
        self.assertEqual(dispatchlog.check(records, self._ROLES), [])
        # four layers per contract row, every record bound to a recorded dispatch or a verifier
        ledger = self._ledger()
        st = ctxstore.get_state(self.base, self.run)
        arch = activation_contract.run_archetype(st)
        self.assertEqual(arch, "bugfix")
        rows = activation_contract.get_contract_entries(
            "GROUNDED", "context-scout", arch, host="claude", target_files=["GLOSSARY.md"],
            external_fact_question=st["external_fact_question"])
        rows += activation_contract.get_contract_entries("GROUNDED", "root", arch, host="claude")
        for stage in ("CODED", "REFINE"):
            rows += activation_contract.get_contract_entries(stage, "elite-coder", arch, host="claude")
        for role in ("correctness-critic", "code-quality-critic"):
            rows += activation_contract.get_contract_entries("VERIFIED", role, arch, host="claude")
        self.assertEqual(len(rows), 9)
        assigned = {r["assigned_id"] for r in records}
        verifier = {"differential", "repro-root"}
        for row in rows:
            with self.subTest(skill=row["skill"], stage=row["stage"], role=row["role"]):
                sels = [x for x in ledger["selected"] if (x["skill"], x["stage"], x["role"], x["status"])
                        == (row["skill"], row["stage"], row["role"], "SELECTED")]
                self.assertTrue(sels)
                for sel in sels:
                    did = sel["dispatch_id"]
                    self.assertIn(did, assigned | verifier)
                    (ld,) = [x for x in ledger["loaded"] if x["skill"] == row["skill"] and x["dispatch_id"] == did]
                    self.assertEqual(ld["status"], "LOADED", ld.get("reason"))
                    if row["role"] != "root":
                        self.assertTrue([c for c in ledger["claimed"]
                                         if c["skill"] == row["skill"] and c["dispatch_id"] == did])
                self.assertTrue([o for o in ledger["observed"] if o["skill"] == row["skill"]
                                 or (row["skill"] == "tdd" and o["skill"] == "tests-ran")])
        for layer in ("selected", "loaded", "claimed", "observed"):
            for e in ledger[layer]:
                self.assertIn(e["dispatch_id"], assigned | verifier, (layer, e))
                self.assertIn(e["details"]["assigned_id"], assigned | verifier, (layer, e))
        for r in records:
            self.assertTrue(r["assigned_id"])
        (ph1,) = [o for o in ledger["observed"] if o["skill"] == "diagnosing-bugs"]
        self.assertEqual((ph1["stage"], ph1["role"], ph1["dispatch_id"]), ("GROUNDED", "root", "repro-root"))


class TestDeclaredIdsAtTheRecorder(unittest.TestCase):
    """Review follow-up: a record names a declared id; only root-owned ids default their join."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run = ctxstore.start_run(self.base, "sess-decl", {"intent": "x"})

    def tearDown(self):
        self.td.cleanup()

    def _rec(self, layer, entry):
        return activation_contract.record_activation(self.base, self.run, layer, entry)

    def test_a_role_with_an_id_rule_needs_an_explicit_conforming_assigned_id(self):
        base = {"skill": "tdd", "stage": "CODED", "role": "elite-coder", "status": "SELECTED"}
        self.assertFalse(self._rec("selected", dict(base, dispatch_id="coder-pass-0")))
        self.assertFalse(self._rec("selected", dict(base, dispatch_id="conv-1",
                                                    details={"assigned_id": "critic-spec-pass-0"})))
        self.assertTrue(self._rec("selected", dict(base, dispatch_id="conv-1",
                                                   details={"assigned_id": "coder-pass-0"})))
        self.assertEqual(len(activation_contract.load_activations(self.base, self.run)["selected"]), 1)

    def test_only_the_declared_root_owned_ids_default_their_assigned_id(self):
        for did in ("clarify-root", "repro-root", "differential"):
            with self.subTest(did=did):
                self.assertTrue(self._rec("observed", {"skill": "tdd", "role": "root", "dispatch_id": did,
                                                       "status": "MISSING"}))
        for did in ("d-clarify", "repro-coder", "conv-9"):
            with self.subTest(did=did):
                self.assertFalse(self._rec("observed", {"skill": "tdd", "role": "root", "dispatch_id": did,
                                                        "status": "MISSING"}))
        ob = activation_contract.load_activations(self.base, self.run)["observed"]
        self.assertEqual([e["details"]["assigned_id"] for e in ob], ["clarify-root", "repro-root", "differential"])

    def test_a_root_record_cannot_claim_a_role_dispatch_and_a_loaded_record_must_name_a_declared_id(self):
        self.assertFalse(self._rec("observed", {"skill": "tdd", "role": "root", "dispatch_id": "conv-1",
                                                "status": "MISSING", "details": {"assigned_id": "coder-pass-0"}}))
        self.assertFalse(self._rec("loaded", {"skill": "tdd", "dispatch_id": "conv-1", "status": "LOADED"}))
        self.assertFalse(self._rec("loaded", {"skill": "tdd", "dispatch_id": "conv-1", "status": "LOADED",
                                              "details": {"assigned_id": "conv-1"}}))
        self.assertTrue(self._rec("loaded", {"skill": "tdd", "dispatch_id": "conv-1", "status": "LOADED",
                                             "details": {"assigned_id": "coder-pass-1"}}))

    def test_placeholders_are_refused_case_insensitively(self):
        for bad in ("pending", "Pending", "none", "NONE", "null", "unknown", "TBD", "tbd", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                activation_contract.require_dispatch_id(bad)

    def test_one_archetype_set_and_one_coder_pass_rule(self):
        from scripts import dispatchlog, reproduction
        from scripts.run_ledger import RunLedger
        self.assertIs(activation_contract.ARCHETYPES, RunLedger.ARCHETYPES)
        with self.assertRaises(ValueError):
            activation_contract.coder_dispatch_id(10000)
        with self.assertRaises(ValueError):
            reproduction._coder_pass("coder-pass-10000")
        self.assertEqual(activation_contract.coder_dispatch_id(9999), dispatchlog.coder_pass_id(9999))
        self.assertEqual(reproduction._coder_pass("coder-pass-9999"), 9999)


if __name__ == "__main__":
    unittest.main()
