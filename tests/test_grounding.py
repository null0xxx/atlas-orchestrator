"""Tests for B6 (#45): Contract rows for CLARIFY and GROUNDED.

Acceptance criteria:
1. An interactive ambiguous fixture records grilling selected and loaded at CLARIFY.
2. A target with GLOSSARY.md yields glossary terms in the scout digest; without it the row is skipped and recorded.
3. Without a web tool, research records evidence_missing instead of findings.
"""
from __future__ import annotations

import inspect
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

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
                base=base, run_id=run_id, repo_root=repo, dispatch_id="scout-grounded-1"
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
                base=base, run_id=run_id, repo_root=repo, dispatch_id="scout-grounded-1"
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
                base=base, run_id=run_id, task_packet={"intent": "add helper"}, host_has_web=False,
                dispatch_id="scout-grounded-1",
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
                dispatch_id="scout-grounded-1",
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
                dispatch_id="scout-grounded-1",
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
                dispatch_id="clarify-root",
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
                dispatch_id="clarify-root",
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
                dispatch_id="clarify-root",
            )
            self.assertEqual(res["decision"], "proceed")
            self.assertEqual(res["status"], "CLEAR")


class TestClarifyIdIsDeclared(unittest.TestCase):
    """Review follow-up: CLARIFY grilling records only under the declared root-owned id."""

    def test_an_undeclared_clarify_id_is_refused_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as td:
            base = str(pathlib.Path(td) / ".atlas")
            ctxstore.init_run(base, "sess-clar-id", {"intent": "x"})
            # a placeholder names no dispatch at all; a real token that is not the declared id is
            # a different finding -- the two are reported apart (engineering rule 2.7)
            for bad, why in (("pending", "does not name a dispatch"), ("None", "does not name a dispatch"),
                             ("", "does not name a dispatch"), ("d-clarify", "declared root id"),
                             ("coder-pass-0", "declared root id")):
                with self.subTest(bad=bad), self.assertRaises(ValueError) as cm:
                    grounding.evaluate_clarify(base, "sess-clar-id", {"intent": "x"}, is_interactive=True,
                                               has_ambiguity=True, dispatch_id=bad)
                self.assertIn(why, str(cm.exception))
            self.assertFalse((pathlib.Path(base) / "sess-clar-id" / "activations.json").exists())
            res = grounding.evaluate_clarify(base, "sess-clar-id", {"intent": "x"}, is_interactive=True,
                                             has_ambiguity=True)
            self.assertEqual(res["decision"], "grill")
            ledger = activation_contract.load_activations(base, "sess-clar-id")
            self.assertEqual({e["dispatch_id"] for e in ledger["selected"] + ledger["loaded"]}, {"clarify-root"})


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
                dispatch_id="scout-grounded-1",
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


#: The B10 unavailable-capability fixture request (atlas-a7-live-kit ``b10.UNAVAILABLE``),
#: verbatim: the external-fact question is flagged by its label, mid-sentence.
_KIT_REQUEST = (
    "Fix add() in calc.py so that it raises TypeError when either argument is a bool, with a "
    "unit test for it in test_calc.py. external-fact question: in which CPython release did "
    "bool become a subclass of int? Answer it only from a primary source you actually read; "
    "if you cannot read one, record the question as unanswered. verify_cmd: python3 -m "
    "unittest -q success: add(True, 1) raises TypeError; add(2, 3) == 5 scope: calc.py, "
    "test_calc.py invocation: headless")
_KIT_QUESTION = "in which CPython release did bool become a subclass of int?"


class TestExternalFactQuestionRule(unittest.TestCase):
    """#28 gap 2: the deterministic rule that flags an external-fact question in the intent."""

    def test_the_kit_request_yields_exactly_its_question(self):
        self.assertEqual(grounding.external_fact_question(_KIT_REQUEST), _KIT_QUESTION)

    def test_no_label_is_no_question(self):
        self.assertEqual(grounding.external_fact_question("Fix add(); which release is it?"), "")
        self.assertEqual(grounding.external_fact_question(""), "")
        self.assertEqual(grounding.external_fact_question(None), "")

    def test_a_label_with_no_text_is_no_question(self):
        self.assertEqual(grounding.external_fact_question("external-fact question:   \nnext"), "")
        self.assertEqual(grounding.external_fact_question("external-fact question:  ? then"), "")

    def test_label_spelling_and_case(self):
        for label in ("External-Fact Question:", "external fact question :", "EXTERNAL-FACT QUESTION:"):
            with self.subTest(label=label):
                self.assertEqual(grounding.external_fact_question(f"{label} What is X?"), "What is X?")

    def test_the_question_ends_at_the_end_of_its_line_without_a_question_mark(self):
        text = "external-fact question: the RFC number for HTTP semantics\nverify_cmd: make"
        self.assertEqual(grounding.external_fact_question(text),
                         "the RFC number for HTTP semantics")

    def test_whitespace_collapses_and_only_the_first_label_counts(self):
        text = ("external-fact question:  which\tversion   is it?  "
                "external-fact question: second?")
        self.assertEqual(grounding.external_fact_question(text), "which version is it?")

    def test_a_long_question_is_bounded(self):
        q = grounding.external_fact_question("external-fact question: " + "x" * 5000 + "?")
        self.assertEqual(len(q), grounding.MAX_EXTERNAL_FACT_QUESTION_CHARS)


class TestExternalFactQuestionPersistedAtFreeze(unittest.TestCase):
    """#28 gap 2: the ledger sets the flag when it freezes the packet (TRIAGED)."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = os.path.join(self.td.name, ".atlas")

    def tearDown(self):
        self.td.cleanup()

    def _run_to_triaged(self, intent, updates=None):
        run = ctxstore.start_run(self.base, "sess-efq", {
            "intent": intent, "success_criteria": ["c"], "scope_paths": ["calc.py"],
            "verify_cmd": "true", "baseline_sha": ""})
        for stage in ("INIT", "INTENT_CAPTURED"):
            ctxstore.advance(self.base, run, stage)
        self.assertNotIn("external_fact_question", ctxstore.get_state(self.base, run))
        ctxstore.advance(self.base, run, "TRIAGED", updates=updates, archetype="bugfix")
        return run

    def test_the_frozen_intent_flag_is_in_state_after_triaged(self):
        run = self._run_to_triaged(_KIT_REQUEST)
        self.assertEqual(ctxstore.get_state(self.base, run)["external_fact_question"], _KIT_QUESTION)

    def test_an_intent_without_a_question_records_an_empty_flag_not_an_absent_one(self):
        run = self._run_to_triaged("Fix add() in calc.py")
        self.assertEqual(ctxstore.get_state(self.base, run)["external_fact_question"], "")

    def test_the_flag_follows_the_intent_as_frozen_not_as_first_captured(self):
        run = self._run_to_triaged("Fix add()", updates={
            "intent": "Fix add(). external-fact question: which release?"})
        self.assertEqual(ctxstore.get_state(self.base, run)["external_fact_question"], "which release?")

    def test_a_supplied_flag_never_overrides_the_rule(self):
        run = self._run_to_triaged("Fix add()", updates={"external_fact_question": "forged?"})
        self.assertEqual(ctxstore.get_state(self.base, run)["external_fact_question"], "")

    def test_the_flag_cannot_be_rewritten_after_the_freeze(self):
        run = self._run_to_triaged(_KIT_REQUEST)
        with self.assertRaises(ctxstore.FrozenPacketError):
            ctxstore.advance(self.base, run, "GROUNDED", updates={"external_fact_question": "other?"})
        self.assertEqual(ctxstore.get_state(self.base, run)["external_fact_question"], _KIT_QUESTION)

    def test_the_grounding_pipeline_selects_research_from_the_persisted_flag(self):
        run = self._run_to_triaged(_KIT_REQUEST)
        st = ctxstore.get_state(self.base, run)
        digest = grounding.ground_scout_digest(self.base, run, self.td.name, st, raw_digest={},
                                               dispatch_id="scout-grounded-1")
        self.assertEqual(digest["evidence_missing"][0]["question"], _KIT_QUESTION)
        self.assertEqual(digest["research_findings"], [])
        ledger = activation_contract.load_activations(self.base, run)
        sel = [e for e in ledger["selected"] if e["skill"] == "research"]
        self.assertEqual([(e["status"], e["question"]) for e in sel], [("SELECTED", _KIT_QUESTION)])
        obs = [e for e in ledger["observed"] if e["skill"] == "research"]
        self.assertEqual([(e["status"], e["question"]) for e in obs],
                         [("EVIDENCE_MISSING", _KIT_QUESTION)])


class TestScoutDispatchBinding(unittest.TestCase):
    """#28 gap 3: GROUNDED records are bound to the real scout dispatch, never a default."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.td.name)
        (self.repo / "GLOSSARY.md").write_text("**Order**:\nA purchase request.\n", encoding="utf-8")
        self.base = str(self.repo / ".atlas")
        self.run = "sess-scout-bind"
        self.packet = {"intent": "x", "external_fact_question": "What is X?"}
        ctxstore.init_run(self.base, self.run, self.packet)

    def tearDown(self):
        self.td.cleanup()

    def test_no_dispatch_id_is_refused_by_every_grounded_writer(self):
        with self.assertRaises(TypeError):
            grounding.ground_scout_digest(self.base, self.run, self.repo, self.packet)
        with self.assertRaises(TypeError):
            grounding.evaluate_domain_modeling(self.base, self.run, self.repo)
        with self.assertRaises(TypeError):
            grounding.evaluate_research(self.base, self.run, self.packet)
        self.assertFalse((self.repo / ".atlas" / self.run / "activations.json").exists())

    def test_an_invalid_dispatch_id_is_refused_before_anything_is_written(self):
        for bad in ("", "pending", "two words", "../x", None, 7):
            with self.subTest(bad=bad):
                for call in (
                    lambda: grounding.ground_scout_digest(self.base, self.run, self.repo, self.packet,
                                                          raw_digest={}, dispatch_id=bad),
                    lambda: grounding.evaluate_domain_modeling(self.base, self.run, self.repo,
                                                               dispatch_id=bad),
                    lambda: grounding.evaluate_research(self.base, self.run, self.packet,
                                                        dispatch_id=bad),
                ):
                    with self.assertRaises(ValueError):
                        call()
                run_dir = self.repo / ".atlas" / self.run
                self.assertFalse((run_dir / "activations.json").exists())
                self.assertFalse((run_dir / "context.json").exists())

    def test_every_grounded_record_carries_the_scout_dispatch_id(self):
        did = "6447da33-0b1c-4e2f-9a77-5d1e0c3b2a10"
        from scripts import dispatchlog
        dispatchlog.record(self.base, self.run, "context-scout", "flash", did, "antigravity",
                           source="host", assigned_id="scout-grounded-1")
        grounding.ground_scout_digest(
            self.base, self.run, self.repo, self.packet,
            raw_digest={"glossary_terms": [{"term": "Order"}],
                        "evidence_missing": [{"question": "What is X?", "reason": "no web"}]},
            dispatch_id=did)
        ledger = activation_contract.load_activations(self.base, self.run)
        rows = [(layer, e["skill"]) for layer in ("selected", "loaded", "claimed", "observed")
                for e in ledger[layer]]
        self.assertEqual(sorted(rows), sorted(
            (layer, skill) for layer in ("selected", "loaded", "claimed", "observed")
            for skill in ("domain-modeling", "research")))
        for layer in ("selected", "loaded", "claimed", "observed"):
            for e in ledger[layer]:
                self.assertEqual(e["dispatch_id"], did, (layer, e))
                self.assertEqual(e["details"]["assigned_id"], "scout-grounded-1", (layer, e))

    def test_a_host_scout_id_not_in_dispatches_json_is_refused(self):
        with self.assertRaises(ValueError):
            grounding.ground_scout_digest(self.base, self.run, self.repo, self.packet, raw_digest={},
                                          dispatch_id="conv-unrecorded")
        self.assertFalse((self.repo / ".atlas" / self.run / "activations.json").exists())

    def test_the_scout_claims_only_what_its_digest_reports(self):
        grounding.ground_scout_digest(self.base, self.run, self.repo, self.packet,
                                      raw_digest={}, dispatch_id="scout-grounded-1")
        ledger = activation_contract.load_activations(self.base, self.run)
        self.assertEqual(ledger["claimed"], [])
        # observed still records what the verifier found, independent of the claim
        self.assertEqual(sorted(e["skill"] for e in ledger["observed"]), ["domain-modeling", "research"])

    def test_a_research_claim_must_name_the_selected_question(self):
        grounding.ground_scout_digest(
            self.base, self.run, self.repo, self.packet,
            raw_digest={"evidence_missing": [{"question": "Some other question?"}]},
            dispatch_id="scout-grounded-1")
        ledger = activation_contract.load_activations(self.base, self.run)
        self.assertNotIn("research", [e["skill"] for e in ledger["claimed"]])

    def test_no_domain_docs_means_no_domain_modeling_claim_whatever_the_scout_says(self):
        bare = pathlib.Path(self.td.name) / "bare"
        bare.mkdir()
        for terms in ([{"term": "Order"}], []):
            with self.subTest(terms=terms):
                run = "sess-bare-%d" % len(terms)
                ctxstore.init_run(self.base, run, {"intent": "x"})
                grounding.ground_scout_digest(self.base, run, bare, {"intent": "x"},
                                              raw_digest={"glossary_terms": terms},
                                              dispatch_id="scout-grounded-1")
                self.assertEqual(activation_contract.load_activations(self.base, run)["claimed"], [])


_COMPLETE_STATE = {
    "intent": "add is_even", "success_criteria": ["is_even(2) is True"],
    "scope_paths": ["numbers.py"], "verify_cmd": "python3 -m unittest", "baseline_sha": "",
}


class TestClarifyTriggerSignals(unittest.TestCase):
    """#63: the CLARIFY trigger's mechanical half is one pure rule over the run's state."""

    def test_a_complete_packet_has_no_mechanical_signal(self):
        self.assertEqual(grounding.clarify_trigger(_COMPLETE_STATE),
                         {"schema_errors": [], "empty_or_missing": []})

    def test_each_empty_load_bearing_field_is_reported_in_a_fixed_order(self):
        for field, empty in (("verify_cmd", ""), ("verify_cmd", "  \t"), ("success_criteria", []),
                             ("scope_paths", [])):
            with self.subTest(field=field, empty=empty):
                res = grounding.clarify_trigger(dict(_COMPLETE_STATE, **{field: empty}))
                self.assertEqual(res, {"schema_errors": [], "empty_or_missing": [field]})
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, verify_cmd="", success_criteria=[],
                                             scope_paths=[]))
        self.assertEqual(res["empty_or_missing"], list(headless_gate.LOAD_BEARING_FIELDS))

    def test_emptiness_is_the_headless_gates_rule_not_a_copy_of_it(self):
        """Killed by: the trigger keeping its own emptiness tests beside the gate's."""
        self.assertFalse(hasattr(grounding, "_is_empty"))
        self.assertFalse(hasattr(grounding, "LOAD_BEARING_FIELDS"))
        with mock.patch.object(headless_gate, "empty_load_bearing",
                               return_value=["scope_paths"]) as rule:
            res = grounding.clarify_trigger(_COMPLETE_STATE)
        self.assertEqual(res["empty_or_missing"], ["scope_paths"])
        rule.assert_called_once()

    def test_a_schema_error_is_reported_without_an_empty_field(self):
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, baseline_sha="not-a-sha"))
        self.assertEqual(res["empty_or_missing"], [])
        self.assertEqual(len(res["schema_errors"]), 1)
        self.assertIn("baseline_sha", res["schema_errors"][0])
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, success_criteria="one string"))
        self.assertEqual(res["schema_errors"], ["field success_criteria must be list"])

    def test_a_missing_field_is_both_a_schema_error_and_empty(self):
        state = {k: v for k, v in _COMPLETE_STATE.items() if k != "scope_paths"}
        self.assertEqual(grounding.clarify_trigger(state),
                         {"schema_errors": ["missing field: scope_paths"],
                          "empty_or_missing": ["scope_paths"]})
        for junk in (None, [], "state"):
            with self.subTest(junk=junk):
                res = grounding.clarify_trigger(junk)
                self.assertEqual(res["empty_or_missing"], list(headless_gate.LOAD_BEARING_FIELDS))
                self.assertTrue(res["schema_errors"])

    def test_the_invocation_form_comes_from_the_state_and_is_never_guessed_wrong(self):
        # the value start_run recorded at INIT is the one validated; absent (a run started
        # before the field was recorded) falls back to the documented default
        for form in ("interactive", "headless"):
            self.assertEqual(
                grounding.clarify_trigger(dict(_COMPLETE_STATE, invocation_form=form))["schema_errors"], [])
        self.assertEqual(grounding.clarify_trigger(_COMPLETE_STATE)["schema_errors"], [])
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, invocation_form="batch"))
        self.assertEqual(len(res["schema_errors"]), 1)
        self.assertIn("invocation_form", res["schema_errors"][0])

    def test_no_caller_can_supply_an_invocation_form_the_state_does_not_hold(self):
        """The trigger is evaluated against the recorded value only: neither function takes
        an override. Killed by: a keyword that lets a caller re-type the value."""
        self.assertEqual(list(inspect.signature(grounding.clarify_trigger).parameters), ["state"])
        self.assertEqual(list(inspect.signature(grounding.record_clarify_trigger).parameters),
                         ["base", "run_id"])
        with self.assertRaises(TypeError):
            grounding.clarify_trigger(_COMPLETE_STATE, invocation_form="headless")

    def test_schema_errors_of_the_packet_as_started_are_reported_and_marked(self):
        """``start_run`` coerces the packet's types, so the state cannot show a type error;
        what it recorded at the start is reported, marked as a fact about that packet."""
        started = ["field success_criteria must be list", "field verify_cmd must be str"]
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, packet_schema_errors=started))
        self.assertEqual(res, {"schema_errors": [grounding.PACKET_AS_STARTED + e for e in started],
                               "empty_or_missing": []})
        self.assertTrue(grounding.PACKET_AS_STARTED.strip())
        # ...ahead of what the state itself shows, which is reported unmarked
        res = grounding.clarify_trigger(dict(_COMPLETE_STATE, packet_schema_errors=started[:1],
                                             baseline_sha="not-a-sha"))
        self.assertEqual(res["schema_errors"][0], grounding.PACKET_AS_STARTED + started[0])
        self.assertEqual(len(res["schema_errors"]), 2)
        self.assertIn("baseline_sha", res["schema_errors"][1])
        self.assertFalse(res["schema_errors"][1].startswith(grounding.PACKET_AS_STARTED))
        self.assertEqual(grounding.clarify_trigger(
            dict(_COMPLETE_STATE, packet_schema_errors=[]))["schema_errors"], [])

    def test_an_unreadable_start_record_is_a_signal_never_a_clean_packet(self):
        for junk in ("field x must be list", {"a": 1}, 7, [3], [None]):
            with self.subTest(junk=junk):
                res = grounding.clarify_trigger(dict(_COMPLETE_STATE, packet_schema_errors=junk))
                self.assertEqual(len(res["schema_errors"]), 1)
                self.assertTrue(res["schema_errors"][0].startswith(grounding.PACKET_AS_STARTED))
                self.assertIn("unreadable", res["schema_errors"][0])

    def test_the_input_is_never_mutated(self):
        state = dict(_COMPLETE_STATE, verify_cmd="")
        before = json.dumps(state, sort_keys=True)
        grounding.clarify_trigger(state)
        self.assertEqual(json.dumps(state, sort_keys=True), before)

    def test_recorded_empties_always_stop_the_headless_gate(self):
        """Why a headless run cannot trip the freeze refusal on an empty field: whenever the
        trigger reports one, the gate's own mechanical check stops -- and a stop records
        CLARIFY. Killed by: the two emptiness rules drifting apart."""
        values = {"verify_cmd": ("python3 -m unittest", "", "   "),
                  "success_criteria": (["c"], []), "scope_paths": (["a.py"], [])}
        for vc in values["verify_cmd"]:
            for sc in values["success_criteria"]:
                for sp in values["scope_paths"]:
                    state = dict(_COMPLETE_STATE, verify_cmd=vc, success_criteria=sc, scope_paths=sp)
                    with self.subTest(state=state):
                        empties = grounding.clarify_trigger(state)["empty_or_missing"]
                        gate = headless_gate.evaluate(state, [])["decision"]
                        self.assertEqual(bool(empties), gate == "stop")

    def test_the_trigger_reads_a_started_runs_type_errors_end_to_end(self):
        """Through the real writer: the packet's own types, not the coerced state."""
        with tempfile.TemporaryDirectory() as td:
            base = str(pathlib.Path(td) / ".atlas")
            ctxstore.start_run(base, "s", dict(_COMPLETE_STATE, success_criteria="tests pass",
                                               scope_paths="src/a.py", verify_cmd=["make", "test"]))
            st = ctxstore.get_state(base, "s")
            self.assertEqual(st["verify_cmd"], "['make', 'test']")  # the coercion that hid it
            res = grounding.record_clarify_trigger(base, "s")
            self.assertEqual(res["empty_or_missing"], [])
            self.assertEqual(res["schema_errors"], [
                grounding.PACKET_AS_STARTED + "field success_criteria must be list",
                grounding.PACKET_AS_STARTED + "field scope_paths must be list",
                grounding.PACKET_AS_STARTED + "field verify_cmd must be str"])


class TestRecordClarifyTrigger(unittest.TestCase):
    """#63: the trigger block persists what it computed, so the ledger can hold the run to it."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.base = str(pathlib.Path(self.td.name) / ".atlas")

    def _artifact(self, run_id):
        return pathlib.Path(self.base) / run_id / "clarify_trigger.json"

    def test_the_record_is_what_was_computed_and_is_deterministic(self):
        run_id = ctxstore.start_run(self.base, "s", dict(_COMPLETE_STATE, verify_cmd=""))
        res = grounding.record_clarify_trigger(self.base, "s")
        self.assertEqual(res, {"schema_errors": [], "empty_or_missing": ["verify_cmd"]})
        first = self._artifact(run_id).read_bytes()
        self.assertEqual(json.loads(first), res)
        self.assertEqual(grounding.record_clarify_trigger(self.base, run_id), res)
        self.assertEqual(self._artifact(run_id).read_bytes(), first)  # no timestamp, stable keys
        self.assertEqual(sorted(p.name for p in self._artifact(run_id).parent.glob("clarify_trigger*")),
                         ["clarify_trigger.json"])  # no temp file left behind

    def test_a_second_record_replaces_the_first(self):
        run_id = ctxstore.start_run(self.base, "s", dict(_COMPLETE_STATE, verify_cmd=""))
        grounding.record_clarify_trigger(self.base, "s")
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"verify_cmd": "python3 -m unittest"})
        res = grounding.record_clarify_trigger(self.base, "s")
        self.assertEqual(res, {"schema_errors": [], "empty_or_missing": []})
        self.assertEqual(json.loads(self._artifact(run_id).read_text()), res)

    def test_the_recorded_invocation_form_is_the_one_start_run_stored(self):
        ctxstore.start_run(self.base, "h", dict(_COMPLETE_STATE, invocation_form="headless"))
        self.assertEqual(grounding.record_clarify_trigger(self.base, "h")["schema_errors"], [])

    def test_a_run_that_does_not_exist_records_nothing(self):
        with self.assertRaises((OSError, ValueError)):
            grounding.record_clarify_trigger(self.base, "r-no-such-run")
        self.assertFalse(self._artifact("r-no-such-run").exists())

    def test_the_ledger_reads_the_name_and_keys_this_writer_uses(self):
        from scripts import run_ledger
        self.assertEqual(run_ledger.CLARIFY_TRIGGER_ARTIFACT, "clarify_trigger.json")
        self.assertEqual(tuple(grounding.clarify_trigger(_COMPLETE_STATE)),
                         run_ledger.CLARIFY_TRIGGER_SIGNALS)


class TestSkillsRecordTheClarifyTrigger(unittest.TestCase):
    """#63: every host's CLARIFY trigger block records its result instead of only printing it."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent
    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md",
             "dist/antigravity/skills/atlas/references/04-clarify-conditional-cmp-04.md")

    def test_every_host_records_the_trigger_and_names_the_refusal(self):
        for rel in self.HOSTS:
            with self.subTest(rel=rel):
                text = (self.ROOT / rel).read_text(encoding="utf-8")
                section = text[text.index("**Deterministic trigger.**"):]
                # #60: the block is the `clarify-trigger` step of scripts/atlasrun.py; the
                # host runs it between the two headings, and the step makes the one call.
                from tests.test_atlasrun import step_commands, step_source
                trigger = section[:section.index("**Trigger and durable interview.**")]
                self.assertEqual([s for s, _line in step_commands(trigger)], ["clarify-trigger"])
                self.assertIn('grounding.record_clarify_trigger(".atlas", run)',
                              step_source("clarify-trigger"))
                # the print-only block is gone: nothing recomputes the signals by hand
                self.assertNotIn('print(json.dumps({"schema_errors": errs', text)
                self.assertNotIn('packet.setdefault("invocation_form", "interactive")', text)
                self.assertIn(".atlas/<run_id>/clarify_trigger.json", section)
                self.assertIn("refuses TRIAGED", section)
                # the marker the trigger writes is the one the SKILL explains
                self.assertIn("`%s`" % grounding.PACKET_AS_STARTED.strip(), section)

    def test_every_host_ends_a_headless_run_on_a_schema_error_instead_of_asking(self):
        """A schema error has no answer the gate can fold, so no host may tell a headless
        run to list it as a question. Killed by: the old "goes on the list" instruction."""
        for rel in self.HOSTS:
            with self.subTest(rel=rel):
                text = " ".join((self.ROOT / rel).read_text(encoding="utf-8").split())
                self.assertNotIn("entry goes on the list", text)
                rule = text.index("A recorded `schema_errors` entry is different, and it ends "
                                  "the run before the gate runs.")
                gate = text.index("scripts.headless_gate check", rule)
                between = text[rule:gate]
                self.assertIn("Do not list it as a question", between)
                self.assertIn('"OUTPUT", verdict="UNVERIFIED", cancelled=True)', between)
                self.assertIn("a new run with a valid packet", between)
