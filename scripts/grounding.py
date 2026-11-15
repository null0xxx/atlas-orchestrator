"""Deterministic grounding and activation contract protocol for CLARIFY and GROUNDED (B6, #45).

Implements:
1. CLARIFY: interactive sessions inject bundled upstream grilling; headless sessions enforce
   A4 stop rule (headless_gate); native grill-me/grilling overrides are retired.
2. GROUNDED: context-scout receives domain-modeling (read mode) if repo has GLOSSARY.md, CONTEXT.md,
   or docs/adr/, yielding glossary terms in the scout digest; absent domain docs, the row is skipped
   and recorded in activations.json.
3. GROUNDED: context-scout receives research when an external-fact question is flagged; without a web tool,
   it records evidence_missing naming the question instead of fabricating findings.

External-fact question (#28 "packet flags an external-fact question"). The flag is derived,
never authored: :func:`external_fact_question` is a pure rule over the request text. The
request flags a question with the label ``external-fact question:`` (case-insensitive,
hyphen or space); the question is the text after the FIRST label, up to and including the
first ``?``, or to the end of that line when there is none, whitespace collapsed and capped
at :data:`MAX_EXTERNAL_FACT_QUESTION_CHARS`. The Run Ledger applies it to the intent as it
stands when the packet freezes (TRIAGED) and persists it as the frozen packet field
``external_fact_question`` -- ``""`` when the rule found no question, so "the rule ran and
found none" never reads like "the rule never ran" (absent: a run frozen before this field
existed). A caller-supplied value is overwritten by the rule at freeze and refused after it.

Dispatch binding (#28 gap 3). Every GROUNDED record names the context-scout dispatch whose
digest it describes. ``dispatch_id`` is a required keyword with no default; it is resolved by
``activation_contract.resolve_assigned_id`` before anything is written -- a root-assigned
``scout-grounded-<n>`` stands for itself, a host id must already be in ``dispatches.json`` --
so a missing, placeholder or unrecorded id is refused (``TypeError``/``ValueError``) instead of
being recorded under an invented one. Every record carries ``details.assigned_id``.

Scout claims. ``claimed`` comes from the scout's own returned digest, only for rows that
were SELECTED: ``domain-modeling`` when it returned glossary terms, ``research`` when it
returned findings or an ``evidence_missing`` entry naming the selected question. A claim is
never proof: ``observed`` is still the grounding verifier's own reading, and the digest's
research findings are replaced by what the verifier allows (nothing, without web fetch).

CLARIFY trigger (#63). Whether a run enters CLARIFY has two halves. The semantic half
(is the request ambiguous?) is the orchestrator's judgment and stays so. The mechanical
half is not: :func:`clarify_trigger` is a pure rule over the run's state -- task-packet
schema errors, and the three load-bearing fields tested for emptiness -- and
:func:`record_clarify_trigger` persists its result as the run artifact
``.atlas/<run_id>/clarify_trigger.json``. The Run Ledger reads that record at the packet
freeze (TRIAGED) and refuses a run whose record holds a signal and whose ledger holds no
CLARIFY record, so "the trigger fired and CLARIFY was skipped" cannot freeze. Three
properties keep an honest run from tripping it: the check is opt-in by the record (a run
that never ran the trigger block is not judged); a recorded empty field always stops the
headless gate (one emptiness rule, ``headless_gate.empty_load_bearing``, called by both),
and a stop records CLARIFY; and the refusal is a refusal to advance, not a verdict -- the
run stays where it was, with nothing written, and continues once CLARIFY is recorded.

Two sources feed ``schema_errors``. The state is validated as it stands. And because
``start_run`` coerces the packet's types into that state (a ``scope_paths`` string becomes
a list of characters, which type-checks), the errors of the packet as it was handed in are
recorded by the ledger at the start (``run_ledger.hidden_packet_schema_errors``) and
reported here marked :data:`PACKET_AS_STARTED`. A marked entry is a fact about the start,
so it never clears: an interview answers it; on a headless run nothing can, and the ledger
refuses the freeze while the record holds any schema error.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

from scripts import activation_contract, ctxstore, dispatchlog, headless_gate, validate
from scripts.run_ledger import (
    CLARIFY_TRIGGER_ARTIFACT,
    CLARIFY_TRIGGER_SIGNALS,
    PACKET_SCHEMA_ERRORS_KEY,
    state_task_packet,
)

_TERM_HEADER_RE = re.compile(r"^\*\*(.+?)\*\*:\s*(.*)$")
_EXTERNAL_FACT_LABEL_RE = re.compile(r"external[- ]fact[ \t]+question[ \t]*:", re.IGNORECASE)
MAX_EXTERNAL_FACT_QUESTION_CHARS = 500
_AVOID_RE = re.compile(r"(?:_Avoid_:|Avoid:)\s*(.*)", re.IGNORECASE)


# --------------------------------------------------------------------------- Seam 0: External-Fact Question Rule
def external_fact_question(intent) -> str:
    """The external-fact question the request flags, or ``""`` (pure; see module docstring)."""
    if not isinstance(intent, str):
        return ""
    m = _EXTERNAL_FACT_LABEL_RE.search(intent)
    if m is None:
        return ""
    rest = intent[m.end():]
    rest = rest.split("\n", 1)[0]
    mark = rest.find("?")
    if mark != -1:
        rest = rest[:mark + 1]
    question = " ".join(rest.split())
    if question == "?":
        return ""
    return question[:MAX_EXTERNAL_FACT_QUESTION_CHARS]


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


def _record(base: str, run_id: str, assigned: str, layer: str, entry: dict) -> bool:
    """Record a GROUNDED scout activation joined to its root-assigned id (``details.assigned_id``)."""
    return activation_contract.record_activation(
        base, run_id, layer, dict(entry, details=dict(entry.get("details") or {}, assigned_id=assigned)))


def evaluate_domain_modeling(
    base: str,
    run_id: str,
    repo_root: pathlib.Path | str,
    *,
    dispatch_id: str,
) -> dict[str, Any]:
    """Evaluate domain-modeling contract row at GROUNDED and record activation."""
    assigned = activation_contract.resolve_assigned_id(base, run_id, "context-scout", dispatch_id)
    root = pathlib.Path(repo_root)
    domain_docs = find_domain_docs(root)

    if domain_docs:
        terms = extract_target_glossary(root)
        # Record selected
        _record(
            base,
            run_id,
            assigned,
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
        _record(base, run_id, assigned, "loaded", load_rec)

        # Record observed
        _record(
            base,
            run_id,
            assigned,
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
        _record(
            base,
            run_id,
            assigned,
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
        _record(
            base,
            run_id,
            assigned,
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
def _research_question(task_packet: dict[str, Any]) -> str | None:
    question = task_packet.get("external_fact_question")
    if not question:
        ext_facts = task_packet.get("external_facts")
        if isinstance(ext_facts, list) and ext_facts:
            question = str(ext_facts[0])
        elif isinstance(ext_facts, str) and ext_facts:
            question = ext_facts
    return question or None


def evaluate_research(
    base: str,
    run_id: str,
    task_packet: dict[str, Any],
    *,
    dispatch_id: str,
    host_has_web: bool = False,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate research contract row under host capability constraints and record activation."""
    assigned = activation_contract.resolve_assigned_id(base, run_id, "context-scout", dispatch_id)
    question = _research_question(task_packet)

    if not question:
        return {"triggered": False, "findings": [], "evidence_missing": []}

    # Research is triggered
    _record(
        base,
        run_id,
        assigned,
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
    _record(base, run_id, assigned, "loaded", load_rec)

    if host_has_web:
        actual_findings = findings or []
        _record(
            base,
            run_id,
            assigned,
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
        _record(
            base,
            run_id,
            assigned,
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


def _record_scout_claims(
    base: str,
    run_id: str,
    raw: dict[str, Any],
    dm_res: dict[str, Any],
    res_res: dict[str, Any],
    question: str | None,
    dispatch_id: str,
) -> None:
    """Record ``claimed`` from the scout's own digest, for SELECTED rows only (advisory)."""
    assigned = activation_contract.resolve_assigned_id(base, run_id, "context-scout", dispatch_id)
    terms = raw.get("glossary_terms")
    if dm_res.get("status") == "OBSERVED" and isinstance(terms, list) and terms:
        _record(base, run_id, assigned, "claimed", {
            "skill": "domain-modeling", "dispatch_id": dispatch_id, "role": "context-scout",
            "stage": "GROUNDED", "status": "CLAIMED", "details": {"glossary_terms": len(terms)},
        })
    if not res_res.get("triggered") or not question:
        return
    found = raw.get("research_findings")
    missing = raw.get("evidence_missing")
    names_q = isinstance(missing, list) and any(
        isinstance(x, dict) and x.get("question") == question for x in missing)
    if (isinstance(found, list) and found) or names_q:
        _record(base, run_id, assigned, "claimed", {
            "skill": "research", "dispatch_id": dispatch_id, "role": "context-scout",
            "stage": "GROUNDED", "status": "CLAIMED", "question": question,
            "details": {"research_findings": len(found) if isinstance(found, list) else 0,
                        "evidence_missing": bool(names_q)},
        })


# --------------------------------------------------------------------------- Seam 3a: CLARIFY Mechanical Trigger
#: Marks a ``schema_errors`` entry that describes the packet as it was handed to
#: ``start_run`` (recorded once, at the start), not the run's state as it stands now.
PACKET_AS_STARTED = "packet as started: "


def _started_schema_errors(state: dict) -> list[str]:
    """The start-time schema errors a state recorded, marked; fail closed when unreadable."""
    started = state.get(PACKET_SCHEMA_ERRORS_KEY)
    if started is None:
        return []
    if not isinstance(started, list) or not all(isinstance(e, str) for e in started):
        return [PACKET_AS_STARTED + "the recorded schema errors are unreadable"]
    return [PACKET_AS_STARTED + e for e in started]


def clarify_trigger(state) -> dict[str, list[str]]:
    """The CLARIFY trigger's mechanical signals for a run state (pure; never mutates it).

    ``schema_errors``: first the errors ``start_run`` recorded for the packet as it was
    handed in (each marked :data:`PACKET_AS_STARTED`; the state cannot show them, its
    types were coerced), then ``validate.validate`` of the packet the state carries
    against the ``task-packet`` schema. ``debug_tokens`` and ``test_glob`` are not
    persisted in state and take their empty values; ``invocation_form`` is the value
    ``start_run`` recorded at INIT, or INIT's default when the state has none -- no
    caller supplies it. ``empty_or_missing``: ``headless_gate.empty_load_bearing`` of the
    state, the gate's own rule and order. A state that is not an object reports every
    field missing.
    """
    st = state if isinstance(state, dict) else {}
    result = {
        "schema_errors": (_started_schema_errors(st)
                          + validate.validate(state_task_packet(st), "task-packet")),
        "empty_or_missing": headless_gate.empty_load_bearing(st),
    }
    return {name: result[name] for name in CLARIFY_TRIGGER_SIGNALS}


def record_clarify_trigger(base: str, run_id: str) -> dict[str, list[str]]:
    """Compute :func:`clarify_trigger` for a run and record it; returns what was recorded.

    Writes ``.atlas/<run_id>/clarify_trigger.json`` atomically (sorted keys, no
    timestamp: the same state always yields the same bytes) and replaces an earlier
    record, so the record is always the LAST trigger evaluation. Raises (``OSError``,
    ``ValueError``) and writes nothing when the run's state cannot be read.
    """
    result = clarify_trigger(ctxstore.get_state(base, run_id))
    ctxstore.write_artifact_atomic(base, run_id, CLARIFY_TRIGGER_ARTIFACT,
                                   json.dumps(result, sort_keys=True, indent=2) + "\n")
    return result


# --------------------------------------------------------------------------- Seam 3: CLARIFY Grilling Protocol
def evaluate_clarify(
    base: str,
    run_id: str,
    task_packet: dict[str, Any],
    is_interactive: bool = True,
    has_ambiguity: bool = False,
    ambiguities: list[dict[str, Any]] | None = None,
    dispatch_id: str = "clarify-root",
    host: str = "antigravity",
) -> dict[str, Any]:
    """Evaluate CLARIFY stage activation for interactive grilling vs headless stop rule.

    CLARIFY is the root's own activity, so its records use the declared root-owned id
    ``clarify-root``; any other id is refused (``ValueError``) before anything is written.
    """
    activation_contract.require_dispatch_id(dispatch_id)
    if dispatch_id != dispatchlog.CLARIFY_ROOT_ID:
        raise ValueError("CLARIFY grilling records under the declared root id 'clarify-root', not %r"
                         % (dispatch_id,))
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
        # Headless session -> grilling is skipped; A4 stop rule applies. The grilling
        # SKIPPED record is written by headless_gate.stop() (one writer, built from the
        # contract) and only on a stop: a proceed never reaches CLARIFY, so owes no row.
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
    *,
    dispatch_id: str,
) -> dict[str, Any]:
    """Execute complete GROUNDED contract pipeline, enrich digest and persist context.json.

    ``dispatch_id`` is the context-scout dispatch that returned ``raw_digest``; the first
    writer (``evaluate_domain_modeling``) refuses it before anything is written when it does
    not name a dispatch.
    """
    raw = dict(raw_digest or {})
    dm_res = evaluate_domain_modeling(base, run_id, repo_root, dispatch_id=dispatch_id)
    res_res = evaluate_research(base, run_id, task_packet, host_has_web=host_has_web, dispatch_id=dispatch_id)
    _record_scout_claims(base, run_id, raw, dm_res, res_res, _research_question(task_packet), dispatch_id)

    digest = dict(raw)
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
