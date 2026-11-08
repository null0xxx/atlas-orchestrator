"""Tests for B6 (#45): Contract rows for CLARIFY and GROUNDED.

Acceptance criteria:
1. An interactive ambiguous fixture records grilling selected and loaded at CLARIFY.
2. A target with GLOSSARY.md yields glossary terms in the scout digest; without it the row is skipped and recorded.
3. Without a web tool, research records evidence_missing instead of findings.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import tempfile
import unittest

from scripts import activation_contract, ctxstore, headless_gate
from scripts import grounding


class TestSeam1DomainModeling(unittest.TestCase):
    """Test Seam 1: Domain modeling and glossary extraction."""

    def test_parse_glossary_markdown_single_context(self):
        doc = """# Ordering Context
Ordering context domain glossary.

## Language

**Order**:
A request to purchase goods or services placed by a customer.
_Avoid_: Purchase, transaction

**Invoice**:
A formal request for payment sent after order fulfillment.
_Avoid_: Bill, payment request

**Customer**:
A registered user or enterprise purchasing items.
"""
        terms = grounding.parse_glossary_markdown(doc)
        self.assertEqual(len(terms), 3)
        self.assertEqual(terms[0]["term"], "Order")
        self.assertIn("request to purchase", terms[0]["definition"])
        self.assertIn("Purchase", terms[0].get("avoid", []))
        self.assertEqual(terms[1]["term"], "Invoice")
        self.assertEqual(terms[2]["term"], "Customer")

    def test_find_domain_docs_detects_glossary_context_and_adr(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "GLOSSARY.md").write_text("# Glossary\n**Term**:\nDef\n", encoding="utf-8")
            (repo / "CONTEXT.md").write_text("# Context\n", encoding="utf-8")
            adr_dir = repo / "docs" / "adr"
            adr_dir.mkdir(parents=True)
            (adr_dir / "0001-init.md").write_text("# ADR 1\n", encoding="utf-8")

            docs = grounding.find_domain_docs(repo)
            doc_names = [pathlib.Path(d).as_posix() for d in docs]
            self.assertIn("GLOSSARY.md", doc_names)
            self.assertIn("CONTEXT.md", doc_names)
            self.assertTrue(any("0001-init.md" in d for d in doc_names))

    def test_extract_target_glossary_returns_empty_when_no_domain_docs(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            terms = grounding.extract_target_glossary(repo)
            self.assertEqual(terms, [])

    def test_target_with_glossary_records_selected_loaded_and_observed_in_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "GLOSSARY.md").write_text(
                "# System\n\n**Account**:\nA security principal.\n_Avoid_: User\n",
                encoding="utf-8",
            )
            base = str(repo / ".atlas")
            run_id = "sess-dm-yes"
            ctxstore.init_run(base, run_id, {"intent": "test glossary"})

            res = grounding.evaluate_domain_modeling(
                base=base, run_id=run_id, repo_root=repo, dispatch_id="d-dm-1"
            )
            self.assertEqual(res["status"], "OBSERVED")
            self.assertEqual(len(res["terms"]), 1)
            self.assertEqual(res["terms"][0]["term"], "Account")

            ledger = activation_contract.load_activations(base, run_id)
            # 1. selected layer has domain-modeling
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SELECTED")

            # 2. loaded layer has domain-modeling
            loaded = [e for e in ledger.get("loaded", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["status"], "LOADED")

            # 3. observed layer has domain-modeling OBSERVED
            obs = [e for e in ledger.get("observed", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["status"], "OBSERVED")
            self.assertEqual(obs[0]["terms_count"], 1)

    def test_target_without_glossary_records_skipped_in_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            base = str(repo / ".atlas")
            run_id = "sess-dm-no"
            ctxstore.init_run(base, run_id, {"intent": "test no glossary"})

            res = grounding.evaluate_domain_modeling(
                base=base, run_id=run_id, repo_root=repo, dispatch_id="d-dm-2"
            )
            self.assertEqual(res["status"], "SKIPPED")
            self.assertEqual(res["terms"], [])

            ledger = activation_contract.load_activations(base, run_id)
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SKIPPED")
            self.assertIn("no domain documentation", sel[0].get("reason", "").lower())

            obs = [e for e in ledger.get("observed", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["status"], "SKIPPED")


class TestSeam2ResearchEvidence(unittest.TestCase):
    """Test Seam 2: Research evidence handling under host capability constraints."""

    def test_packet_without_external_facts_does_not_trigger_research(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            run_id = "sess-res-none"
            ctxstore.init_run(base, run_id, {"intent": "add helper"})
            res = grounding.evaluate_research(
                base=base, run_id=run_id, task_packet={"intent": "add helper"}, host_has_web=False
            )
            self.assertFalse(res["triggered"])

    def test_packet_with_external_facts_and_web_tool_records_findings(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            run_id = "sess-res-web"
            ctxstore.init_run(base, run_id, {"intent": "rfc check"})
            findings = [
                {"claim": "HTTP 418 is standard in RFC 9110", "citation": "https://www.rfc-editor.org/rfc/rfc9110"}
            ]
            res = grounding.evaluate_research(
                base=base,
                run_id=run_id,
                task_packet={
                    "intent": "rfc check",
                    "external_fact_question": "What is status of 418 in RFC 9110?",
                },
                host_has_web=True,
                dispatch_id="d-res-web",
                findings=findings,
            )
            self.assertTrue(res["triggered"])
            self.assertEqual(res["status"], "OBSERVED")
            self.assertEqual(len(res["findings"]), 1)
            self.assertEqual(res["evidence_missing"], [])

            ledger = activation_contract.load_activations(base, run_id)
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "research"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SELECTED")

            loaded = [e for e in ledger.get("loaded", []) if e.get("skill") == "research"]
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["status"], "LOADED")

            obs = [e for e in ledger.get("observed", []) if e.get("skill") == "research"]
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["status"], "OBSERVED")

    def test_packet_with_external_facts_without_web_tool_records_evidence_missing(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            run_id = "sess-res-noweb"
            ctxstore.init_run(base, run_id, {"intent": "api check"})
            q = "What is the rate limit on Endpoint X?"
            res = grounding.evaluate_research(
                base=base,
                run_id=run_id,
                task_packet={
                    "intent": "api check",
                    "external_fact_question": q,
                },
                host_has_web=False,
                dispatch_id="d-res-noweb",
            )
            self.assertTrue(res["triggered"])
            self.assertEqual(res["status"], "EVIDENCE_MISSING")
            self.assertEqual(res["findings"], [])  # Nothing fabricated
            self.assertEqual(len(res["evidence_missing"]), 1)
            self.assertEqual(res["evidence_missing"][0]["question"], q)
            self.assertIn("web tool", res["evidence_missing"][0]["reason"].lower())

            ledger = activation_contract.load_activations(base, run_id)
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "research"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SELECTED")

            loaded = [e for e in ledger.get("loaded", []) if e.get("skill") == "research"]
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["status"], "LOADED")

            obs = [e for e in ledger.get("observed", []) if e.get("skill") == "research"]
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["status"], "EVIDENCE_MISSING")
            self.assertEqual(obs[0]["question"], q)


class TestSeam3ClarifyGrilling(unittest.TestCase):
    """Test Seam 3: CLARIFY grilling protocol in interactive vs headless sessions."""

    def test_interactive_ambiguous_fixture_records_grilling_selected_and_loaded(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            run_id = "sess-clar-int"
            ctxstore.init_run(base, run_id, {"intent": "ambiguous request"})

            res = grounding.evaluate_clarify(
                base=base,
                run_id=run_id,
                task_packet={"intent": "ambiguous request"},
                is_interactive=True,
                has_ambiguity=True,
                dispatch_id="d-clar-int",
                host="antigravity",
            )
            self.assertEqual(res["decision"], "grill")
            self.assertEqual(res["skill"], "grilling")
            self.assertEqual(res["status"], "LOADED")
            self.assertIn("Atlas note:", res.get("injection", ""))

            ledger = activation_contract.load_activations(base, run_id)
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "grilling"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SELECTED")

            loaded = [e for e in ledger.get("loaded", []) if e.get("skill") == "grilling"]
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["status"], "LOADED")

    def test_headless_ambiguous_fixture_applies_a4_stop_rule_and_skips_grilling(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            packet = {
                "intent": "ambiguous headless",
                "success_criteria": ["passes"],
                "scope_paths": ["a.py"],
                "verify_cmd": "python3 -m unittest",
            }
            run_id = "sess-clar-hl"
            ctxstore.init_run(base, run_id, packet)

            ambiguities = [
                {
                    "id": "q1",
                    "category": "scope",
                    "question": "Should we modify b.py as well?",
                    "recommendation": "yes",
                }
            ]

            res = grounding.evaluate_clarify(
                base=base,
                run_id=run_id,
                task_packet=packet,
                is_interactive=False,
                has_ambiguity=True,
                ambiguities=ambiguities,
                dispatch_id="d-clar-hl",
                host="antigravity",
            )
            # Headless stop rule must trigger stop
            self.assertEqual(res["decision"], "stop")
            self.assertEqual(res["skill"], "grilling")
            self.assertEqual(res["status"], "SKIPPED")

            # Ledger records skipped grilling
            ledger = activation_contract.load_activations(base, run_id)
            sel = [e for e in ledger.get("selected", []) if e.get("skill") == "grilling"]
            self.assertEqual(len(sel), 1)
            self.assertEqual(sel[0]["status"], "SKIPPED")
            self.assertIn("headless", sel[0].get("reason", "").lower())

            # Verify state stopped at CLARIFY with awaiting_input
            st = ctxstore.get_state(base, run_id)
            self.assertEqual(st.get("clarify_status"), "awaiting_input")
            self.assertEqual(st.get("current_state"), "CLARIFY")

    def test_interactive_clear_fixture_skips_clarify(self):
        with tempfile.TemporaryDirectory() as td:
            base = td
            run_id = "sess-clar-clear"
            ctxstore.init_run(base, run_id, {"intent": "clear task"})
            res = grounding.evaluate_clarify(
                base=base,
                run_id=run_id,
                task_packet={"intent": "clear task"},
                is_interactive=True,
                has_ambiguity=False,
                dispatch_id="d-clar-clear",
            )
            self.assertEqual(res["decision"], "proceed")
            self.assertEqual(res["status"], "CLEAR")


class TestSeam4GroundScoutDigest(unittest.TestCase):
    """Test Seam 4: Full grounding pipeline produces enriched context.json artifact."""

    def test_full_grounding_pipeline_with_glossary_and_no_web(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            (repo / "GLOSSARY.md").write_text(
                "# Context\n\n**Payload**: A transmission packet.\n_Avoid_: Body\n",
                encoding="utf-8",
            )
            base = str(repo / ".atlas")
            packet = {
                "intent": "check spec",
                "external_fact_question": "What is the standard baud rate?",
            }
            run_id = "sess-pipe-1"
            ctxstore.init_run(base, run_id, packet)

            raw_digest = {
                "repo_mode": "small",
                "relevant_files": [{"path": "src/payload.py", "why": "source", "sha": "abc"}],
                "conventions": ["PEP8"],
                "constraints": ["Python 3.10+"],
            }

            enriched = grounding.ground_scout_digest(
                base=base,
                run_id=run_id,
                repo_root=repo,
                task_packet=packet,
                raw_digest=raw_digest,
                host="antigravity",
                host_has_web=False,
                dispatch_id="d-scout-full",
            )

            # Check returned enriched digest
            self.assertEqual(enriched["repo_mode"], "small")
            self.assertEqual(len(enriched["relevant_files"]), 1)
            self.assertEqual(len(enriched["glossary_terms"]), 1)
            self.assertEqual(enriched["glossary_terms"][0]["term"], "Payload")
            self.assertEqual(len(enriched["evidence_missing"]), 1)
            self.assertEqual(
                enriched["evidence_missing"][0]["question"], "What is the standard baud rate?"
            )
            self.assertEqual(enriched["research_findings"], [])

            # Check persisted context.json artifact
            ctx_path = pathlib.Path(base) / run_id / "context.json"
            self.assertTrue(ctx_path.is_file())
            persisted = json.loads(ctx_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["glossary_terms"][0]["term"], "Payload")
            self.assertEqual(len(persisted["evidence_missing"]), 1)

            # Check activations ledger
            ledger = activation_contract.load_activations(base, run_id)
            dm_obs = [e for e in ledger.get("observed", []) if e.get("skill") == "domain-modeling"]
            self.assertEqual(dm_obs[0]["status"], "OBSERVED")
            res_obs = [e for e in ledger.get("observed", []) if e.get("skill") == "research"]
            self.assertEqual(res_obs[0]["status"], "EVIDENCE_MISSING")


class TestContractRowSpecializations(unittest.TestCase):
    """Test get_contract_entries and render_skill_injection updates."""

    def test_get_contract_entries_scout_domain_modeling(self):
        # Target files containing glossary
        entries = activation_contract.get_contract_entries(
            stage="GROUNDED",
            role="context-scout",
            host="antigravity",
            target_files=["GLOSSARY.md", "main.py"],
        )
        skills = [e["skill"] for e in entries]
        self.assertIn("domain-modeling", skills)
        dm = next(e for e in entries if e["skill"] == "domain-modeling")
        self.assertEqual(dm["status"], "SELECTED")

        # Target files without domain docs
        entries_none = activation_contract.get_contract_entries(
            stage="GROUNDED",
            role="context-scout",
            host="antigravity",
            target_files=["main.py", "utils.py"],
        )
        dm_skipped = next(e for e in entries_none if e["skill"] == "domain-modeling")
        self.assertEqual(dm_skipped["status"], "SKIPPED")

    def test_get_contract_entries_scout_research(self):
        entries = activation_contract.get_contract_entries(
            stage="GROUNDED",
            role="context-scout",
            host="antigravity",
            external_fact_question="What is the latest protocol revision?",
        )
        skills = [e["skill"] for e in entries]
        self.assertIn("research", skills)
        res = next(e for e in entries if e["skill"] == "research")
        self.assertEqual(res["status"], "SELECTED")

    def test_get_contract_entries_clarify_interactive_vs_headless(self):
        entries_int = activation_contract.get_contract_entries(
            stage="CLARIFY", role="root", host="antigravity", interactive=True, has_ambiguity=True
        )
        self.assertEqual(len(entries_int), 1)
        self.assertEqual(entries_int[0]["skill"], "grilling")
        self.assertEqual(entries_int[0]["status"], "SELECTED")

        entries_hl = activation_contract.get_contract_entries(
            stage="CLARIFY", role="root", host="antigravity", interactive=False, has_ambiguity=True
        )
        self.assertEqual(len(entries_hl), 1)
        self.assertEqual(entries_hl[0]["skill"], "grilling")
        self.assertEqual(entries_hl[0]["status"], "SKIPPED")

    def test_render_skill_injection_specialized_role_notes(self):
        out_dm = activation_contract.render_skill_injection("domain-modeling", role="context-scout")
        self.assertIn("domain-modeling is active in read-only mode", out_dm)

        out_res = activation_contract.render_skill_injection("research", role="context-scout")
        self.assertIn("scout itself is the research worker", out_res)

        out_grill = activation_contract.render_skill_injection("grilling", role="root")
        self.assertIn("injected for interactive intent clarification", out_grill)


if __name__ == "__main__":
    unittest.main()
