"""Deterministic grounding and activation contract protocol for CLARIFY and GROUNDED (B6, #45).

Implements:
1. CLARIFY: interactive sessions inject bundled upstream grilling; headless sessions enforce
   A4 stop rule (headless_gate); native grill-me/grilling overrides are retired.
2. GROUNDED: context-scout receives domain-modeling (read mode) if repo has GLOSSARY.md, CONTEXT.md,
   or docs/adr/, yielding glossary terms in the scout digest; absent domain docs, the row is skipped
   and recorded in activations.json.
3. GROUNDED: context-scout receives research when an external-fact question is flagged; without a web tool,
   it records evidence_missing naming the question instead of fabricating findings.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

from scripts import activation_contract, ctxstore, headless_gate

_TERM_HEADER_RE = re.compile(r"^\*\*(.+?)\*\*:\s*(.*)$")
_AVOID_RE = re.compile(r"(?:_Avoid_:|Avoid:)\s*(.*)", re.IGNORECASE)


# --------------------------------------------------------------------------- Seam 1: Domain Modeling & Glossary Extraction
def parse_glossary_markdown(content: str) -> list[dict[str, Any]]:
    """Parse Markdown glossary text into structured terms.

    Follows GLOSSARY-FORMAT.md from upstream domain-modeling:
    **Term**:
    Description text.
    _Avoid_: Alternative, Synonyms
    """
    terms: list[dict[str, Any]] = []
    current_term: dict[str, Any] | None = None
    desc_lines: list[str] = []

    for line in content.splitlines():
        line_str = line.strip()
        if not line_str or line_str.startswith("#"):
            if current_term and desc_lines:
                _finalize_term(current_term, desc_lines)
                terms.append(current_term)
                current_term = None
                desc_lines = []
            continue

        m = _TERM_HEADER_RE.match(line_str)
        if m:
            if current_term:
                _finalize_term(current_term, desc_lines)
                terms.append(current_term)
            term_name = m.group(1).strip()
            rest = m.group(2).strip()
            current_term = {"term": term_name, "definition": "", "avoid": []}
            desc_lines = [rest] if rest else []
        else:
            if current_term is not None:
                desc_lines.append(line_str)

    if current_term:
        _finalize_term(current_term, desc_lines)
        terms.append(current_term)

    return terms


def _finalize_term(term_dict: dict[str, Any], lines: list[str]) -> None:
    defn_lines: list[str] = []
    avoid_list: list[str] = []
    for line in lines:
        m_avoid = _AVOID_RE.search(line)
        if m_avoid:
            raw_avoid = m_avoid.group(1).strip().rstrip("_").strip()
            avoid_list.extend([a.strip() for a in raw_avoid.split(",") if a.strip()])
        else:
            defn_lines.append(line)

    term_dict["definition"] = " ".join(defn_lines).strip()
    term_dict["avoid"] = avoid_list


def find_domain_docs(repo_root: pathlib.Path | str) -> list[str]:
    """Find all domain documentation files in the repository."""
    root = pathlib.Path(repo_root)
    if not root.is_dir():
        return []

    found: list[str] = []
    # 1. Root files
    for name in ("GLOSSARY.md", "glossary.md", "CONTEXT.md", "context.md", "GLOSSARY-MAP.md", "glossary-map.md"):
        cand = root / name
        if cand.is_file():
            found.append(cand.relative_to(root).as_posix())

    # 2. ADR files
    for adr_dir_name in ("docs/adr", "adr"):
        adr_dir = root / adr_dir_name
        if adr_dir.is_dir():
            for p in sorted(adr_dir.glob("*.md")):
                if p.is_file():
                    found.append(p.relative_to(root).as_posix())

    return sorted(set(found))


def extract_target_glossary(repo_root: pathlib.Path | str) -> list[dict[str, Any]]:
    """Extract and merge domain terms from all glossary files in the repository."""
    root = pathlib.Path(repo_root)
    docs = find_domain_docs(root)
    if not docs:
        return []

    merged: dict[str, dict[str, Any]] = {}
    for rel in docs:
        if "glossary" in rel.lower() or "context" in rel.lower():
            file_path = root / rel
            try:
                text = activation_contract._read_bounded_text(file_path)
                terms = parse_glossary_markdown(text)
                for t in terms:
                    key = t["term"].lower()
                    if key not in merged:
                        merged[key] = t
            except OSError:
                continue

    return sorted(merged.values(), key=lambda t: t["term"].lower())


def evaluate_domain_modeling(
    base: str,
    run_id: str,
    repo_root: pathlib.Path | str,
    dispatch_id: str = "d-scout",
) -> dict[str, Any]:
    """Evaluate domain-modeling contract row at GROUNDED and record activation."""
    root = pathlib.Path(repo_root)
    domain_docs = find_domain_docs(root)

    if domain_docs:
        terms = extract_target_glossary(root)
        # Record selected
        activation_contract.record_activation(
            base,
            run_id,
            "selected",
            {
                "skill": "domain-modeling",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "SELECTED",
                "trigger": "target contains domain documentation",
            },
        )
        # Record loaded
        load_rec = activation_contract.resolve_skill_load("domain-modeling", dispatch_id=dispatch_id)
        activation_contract.record_activation(base, run_id, "loaded", load_rec)

        # Record observed
        activation_contract.record_activation(
            base,
            run_id,
            "observed",
            {
                "skill": "domain-modeling",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "OBSERVED",
                "terms_count": len(terms),
            },
        )
        return {"status": "OBSERVED", "terms": terms}
    else:
        # Record skipped in selected & observed
        activation_contract.record_activation(
            base,
            run_id,
            "selected",
            {
                "skill": "domain-modeling",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "SKIPPED",
                "reason": "no domain documentation in target",
                "trigger": "target contains domain documentation",
            },
        )
        activation_contract.record_activation(
            base,
            run_id,
            "observed",
            {
                "skill": "domain-modeling",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "SKIPPED",
                "reason": "no domain documentation in target",
            },
        )
        return {"status": "SKIPPED", "terms": []}


# --------------------------------------------------------------------------- Seam 2: Research Evidence Handling
def evaluate_research(
    base: str,
    run_id: str,
    task_packet: dict[str, Any],
    host_has_web: bool = False,
    dispatch_id: str = "d-scout",
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate research contract row under host capability constraints and record activation."""
    question = task_packet.get("external_fact_question")
    if not question:
        ext_facts = task_packet.get("external_facts")
        if isinstance(ext_facts, list) and ext_facts:
            question = str(ext_facts[0])
        elif isinstance(ext_facts, str) and ext_facts:
            question = ext_facts

    if not question:
        return {"triggered": False, "findings": [], "evidence_missing": []}

    # Research is triggered
    activation_contract.record_activation(
        base,
        run_id,
        "selected",
        {
            "skill": "research",
            "dispatch_id": dispatch_id,
            "role": "context-scout",
            "stage": "GROUNDED",
            "status": "SELECTED",
            "trigger": "packet flags external-fact question",
            "question": question,
        },
    )
    load_rec = activation_contract.resolve_skill_load("research", dispatch_id=dispatch_id)
    activation_contract.record_activation(base, run_id, "loaded", load_rec)

    if host_has_web:
        actual_findings = findings or []
        activation_contract.record_activation(
            base,
            run_id,
            "observed",
            {
                "skill": "research",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "OBSERVED",
                "findings_count": len(actual_findings),
                "question": question,
            },
        )
        return {
            "triggered": True,
            "status": "OBSERVED",
            "findings": actual_findings,
            "evidence_missing": [],
        }
    else:
        missing = [
            {
                "question": question,
                "status": "evidence_missing",
                "reason": "web tool not available on host",
            }
        ]
        activation_contract.record_activation(
            base,
            run_id,
            "observed",
            {
                "skill": "research",
                "dispatch_id": dispatch_id,
                "role": "context-scout",
                "stage": "GROUNDED",
                "status": "EVIDENCE_MISSING",
                "question": question,
                "reason": "web tool not available on host",
            },
        )
        return {
            "triggered": True,
            "status": "EVIDENCE_MISSING",
            "findings": [],  # Nothing fabricated
            "evidence_missing": missing,
        }


# --------------------------------------------------------------------------- Seam 3: CLARIFY Grilling Protocol
def evaluate_clarify(
    base: str,
    run_id: str,
    task_packet: dict[str, Any],
    is_interactive: bool = True,
    has_ambiguity: bool = False,
    ambiguities: list[dict[str, Any]] | None = None,
    dispatch_id: str = "d-clarify",
    host: str = "antigravity",
) -> dict[str, Any]:
    """Evaluate CLARIFY stage activation for interactive grilling vs headless stop rule."""
    if not has_ambiguity:
        return {"decision": "proceed", "status": "CLEAR"}

    if is_interactive:
        # Interactive session with ambiguity -> select and load upstream grilling
        activation_contract.record_activation(
            base,
            run_id,
            "selected",
            {
                "skill": "grilling",
                "dispatch_id": dispatch_id,
                "role": "root",
                "stage": "CLARIFY",
                "status": "SELECTED",
                "trigger": "interactive intent clarification",
            },
        )
        load_rec = activation_contract.resolve_skill_load("grilling", dispatch_id=dispatch_id)
        activation_contract.record_activation(base, run_id, "loaded", load_rec)

        injection = activation_contract.render_skill_injection("grilling", host=host, role="root")
        return {
            "decision": "grill",
            "skill": "grilling",
            "status": "LOADED",
            "injection": injection,
        }
    else:
        # Headless session -> grilling is skipped; A4 stop rule applies
        activation_contract.record_activation(
            base,
            run_id,
            "selected",
            {
                "skill": "grilling",
                "dispatch_id": dispatch_id,
                "role": "root",
                "stage": "CLARIFY",
                "status": "SKIPPED",
                "reason": "headless execution requires A4 stop rule",
                "trigger": "headless stop rule",
            },
        )
        activation_contract.record_activation(
            base,
            run_id,
            "observed",
            {
                "skill": "grilling",
                "dispatch_id": dispatch_id,
                "role": "root",
                "stage": "CLARIFY",
                "status": "SKIPPED",
                "reason": "headless execution requires A4 stop rule",
            },
        )

        gate_res = headless_gate.evaluate(task_packet, ambiguities or [])
        if gate_res.get("decision") == "stop":
            headless_gate.stop(base, run_id, gate_res)
            return {
                "decision": "stop",
                "skill": "grilling",
                "status": "SKIPPED",
                "questions": gate_res.get("questions", []),
            }
        else:
            headless_gate._write(base, run_id, "assumptions.json", gate_res.get("assumptions", []))
            headless_gate._write(base, run_id, "headless_gate.json", {"decision": "proceed"})
            return {
                "decision": "proceed",
                "skill": "grilling",
                "status": "SKIPPED",
                "assumptions": gate_res.get("assumptions", []),
            }


# --------------------------------------------------------------------------- Seam 4: Full Grounding Pipeline
def ground_scout_digest(
    base: str,
    run_id: str,
    repo_root: pathlib.Path | str,
    task_packet: dict[str, Any],
    raw_digest: dict[str, Any] | None = None,
    host: str = "antigravity",
    host_has_web: bool = False,
    dispatch_id: str = "d-scout",
) -> dict[str, Any]:
    """Execute complete GROUNDED contract pipeline, enrich digest and persist context.json."""
    dm_res = evaluate_domain_modeling(base, run_id, repo_root, dispatch_id=dispatch_id)
    res_res = evaluate_research(base, run_id, task_packet, host_has_web=host_has_web, dispatch_id=dispatch_id)

    digest = dict(raw_digest or {})
    digest.setdefault("repo_mode", "small")
    digest.setdefault("relevant_files", [])
    digest.setdefault("conventions", [])
    digest.setdefault("constraints", [])
    digest.setdefault("entry_points", [])
    digest.setdefault("conflicts", [])
    digest.setdefault("untrusted_excerpts", [])
    digest.setdefault("index", [])

    digest["glossary_terms"] = dm_res.get("terms", [])
    digest["evidence_missing"] = res_res.get("evidence_missing", [])
    digest["research_findings"] = res_res.get("findings", [])

    ctxstore.write_artifact(base, run_id, "context.json", digest)
    return digest
