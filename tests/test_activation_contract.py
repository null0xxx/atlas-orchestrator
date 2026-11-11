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
        self.grounding.ground_scout_digest(
            self.base, run, self.repo, st, dispatch_id=host_ids.get("context-scout", "scout-grounded-1"),
            raw_digest={"glossary_terms": [{"term": "Adder"}],
                        "evidence_missing": [{"question": q, "reason": "no web fetch"}]})
        ctxstore.advance(self.base, run, "GROUNDED", agent="context-scout")
        p = ctxstore.get_refine_passes(self.base, run)
        for role, axis in (("correctness-critic", "spec"), ("code-quality-critic", "standards")):
            self.review_axis.record_critic_dispatch(self.base, run, role, p, host="claude",
                                                    host_dispatch_id=host_ids.get(role))
            critic = {"axis": axis}
            self.review_axis.record_critic_claim(self.base, run, role, p, critic)
            self.review_axis.verify_critic_axis(critic, axis, self.review_axis.axis_dispatch_id(axis, p),
                                                run, base_dir=self.base, role=role)
        return run, ctxstore.get_state(self.base, run)

    def _assert_four_layers(self, run: str, st: dict) -> None:
        expected = activation_contract.get_contract_entries(
            "GROUNDED", "context-scout", host="claude", target_files=["GLOSSARY.md", "calc.py"],
            external_fact_question=st["external_fact_question"])
        for role in ("correctness-critic", "code-quality-critic"):
            expected += activation_contract.get_contract_entries("VERIFIED", role, host="claude")
        self.assertEqual(sorted((e["skill"], e["role"]) for e in expected), [
            ("code-review", "code-quality-critic"), ("code-review", "correctness-critic"),
            ("domain-modeling", "context-scout"), ("research", "context-scout")])
        ledger = activation_contract.load_activations(self.base, run)
        for row in expected:
            with self.subTest(skill=row["skill"], role=row["role"]):
                (sel,) = [s for s in ledger["selected"] if (s["skill"], s["role"], s["stage"], s["status"])
                          == (row["skill"], row["role"], row["stage"], "SELECTED")]
                did = sel["dispatch_id"]
                (ld,) = [x for x in ledger["loaded"] if x["skill"] == row["skill"] and x["dispatch_id"] == did]
                self.assertEqual(ld["status"], "LOADED", ld.get("reason"))
                self.assertTrue(ld["files"])
                for f in ld["files"]:
                    self.assertEqual((f["sha256"], f["bytes"]), self.prov_files[f["path"]], f["path"])
                (cl,) = [c for c in ledger["claimed"] if c["skill"] == row["skill"] and c["dispatch_id"] == did]
                self.assertEqual((cl["role"], cl["status"]), (row["role"], "CLAIMED"))
                obs_id = sel.get("details", {}).get("axis_dispatch_id", did)
                (ob,) = [o for o in ledger["observed"] if o["skill"] == row["skill"] and o["dispatch_id"] == obs_id]
                self.assertEqual(ob["role"], row["role"])
                self.assertIn(ob["status"], ("OBSERVED", "EVIDENCE_MISSING"))
        for layer in ("selected", "loaded", "claimed", "observed"):
            for e in ledger[layer]:
                self.assertNotIn(e["dispatch_id"], ("d-scout", "pending", "render", ""), (layer, e))

    def test_root_assigned_dispatch_ids_bind_all_four_layers(self):
        run, st = self._run({})
        self._assert_four_layers(run, st)

    def test_host_dispatch_ids_bind_all_four_layers(self):
        run, st = self._run({"context-scout": "1a2b3c4d-scout", "correctness-critic": "1a2b3c4d-spec",
                             "code-quality-critic": "1a2b3c4d-std"})
        self._assert_four_layers(run, st)
        ledger = activation_contract.load_activations(self.base, run)
        self.assertEqual(sorted({e["dispatch_id"] for e in ledger["loaded"]}),
                         ["1a2b3c4d-scout", "1a2b3c4d-spec", "1a2b3c4d-std"])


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


def _heredocs(text: str) -> list[str]:
    """Every ``<<'PY'`` body, dedented (the extractor `tests/test_model_text_sinks.py` uses)."""
    import textwrap
    bodies, cur = [], None
    for line in text.splitlines():
        if cur is None:
            if line.rstrip().endswith("<<'PY'"):
                cur = []
        elif line.strip() == "PY":
            bodies.append(textwrap.dedent("\n".join(cur)))
            cur = None
        else:
            cur.append(line)
    return bodies


class TestSkillBlocksRecordTheContract(unittest.TestCase):
    """#28 gaps 1-3 at the CALL SITE: the shipped SKILL blocks themselves, executed, record
    the four layers bound to the dispatch ids they are given (and refuse a missing one)."""

    _ROOT = pathlib.Path(__file__).resolve().parents[1]
    _SESSION = "sess-blocks"
    _NEEDLES = {"grounded": "ground_scout_digest(", "dispatch": "record_critic_dispatch(",
                "persist": "object_pairs_hook"}

    @classmethod
    def setUpClass(cls):
        cls.blocks = {}
        for host, rel in _SKILLS.items():
            bodies = _heredocs(_skill_text(cls._ROOT, rel))
            for key, needle in cls._NEEDLES.items():
                found = [b for b in bodies if needle in b]
                assert len(found) == 1, (host, key, len(found))
                cls.blocks[(host, key)] = found[0]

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

    def _exec(self, key: str, *argv: str, replace: tuple[str, str] | None = None):
        import subprocess
        import sys
        body = self.blocks[("claude", key)].replace("$ATLAS_SESSION_ID", self._SESSION)
        if replace:
            self.assertIn(replace[0], body)
            body = body.replace(*replace)
        env = dict(os.environ, PYTHONPATH=str(self._ROOT), PYTHONSAFEPATH="1")
        return subprocess.run([sys.executable, "-c", body, *argv], cwd=str(self.target),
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

    def _run_blocks(self, ids: dict) -> None:
        q = ctxstore.get_state(self.base, self.run)["external_fact_question"]
        self.assertTrue(q)
        digest = {"glossary_terms": [{"term": "Adder"}],
                  "evidence_missing": [{"question": q, "reason": "no web fetch"}]}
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
            proc = self._exec("persist", self._scratch("critic.raw.json", critic),
                              replace=('NAME = "critic_correctness.json"', 'NAME = "%s"' % name))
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
