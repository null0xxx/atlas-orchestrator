"""Data-driven activation contract for bundled upstream engineering skills (B2, #41).

Replaces keyword ranking with a deterministic, stage/role/archetype-keyed contract.
Returns the internal skills to inject per role dispatch. The layer is advisory:
corrupt or missing files yield status='MISSING' fail-open, and the presence or
absence of activation records never feeds verdict.gate or verdict.merge.

Four record layers:
* ``selected``: skills chosen by the contract at dispatch (stamped by root).
* ``loaded``: files resolved and verified against provenance.json sha256 digests.
* ``claimed``: role self-attestation parsed from output (e.g. coder self-check).
* ``observed``: deterministic verifier evidence (e.g. red-to-green differential).

Artifact path: ``.atlas/<run_id>/activations.json``.

Dispatch binding (#28 "Activation evidence"): every record names the dispatch that
served its contract row. :func:`require_dispatch_id` is the one check the root-side
writers (``grounding``, ``review_axis``) run before they write anything: a missing,
placeholder (``pending``, ``none``, ...) or non-token id is refused with ``ValueError``, never
replaced by a default. The id is the host's own id for the dispatch where the host
returns one and the run records it (``dispatchlog``, Antigravity's ``conversationId``),
otherwise the root-assigned id of that dispatch (``scout-grounded-<n>``,
``critic-<axis>-pass-<n>``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import ctxstore, safewrap, validate  # noqa: E402
from scripts import dispatchlog  # noqa: E402  (the one place id rules are declared)
from scripts.run_ledger import RunLedger  # noqa: E402  (the one archetype set)

_DEFAULT_REF_ROOT = _ROOT / "references" / "upstream-skills"
_DEFAULT_PROVENANCE = _DEFAULT_REF_ROOT / "provenance.json"
_ARTIFACT_NAME = "activations.json"
_LAYERS = frozenset({"selected", "loaded", "claimed", "observed"})
_MAX_TEXT_CHARS = 4 * 1024 * 1024
KNOWN_HOSTS = frozenset({"antigravity", "claude", "codex", "opencode"})

_FENCE_OPEN_RE = re.compile(r"\A([`~])\1{2,}[ \t]*(.*)\Z")
_FENCE_CLOSE_RE = re.compile(r"\A([`~])\1{2,}[ \t]*\Z")
_KEY_LINE_RE = re.compile(r"\A([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*)\Z")
_STATUS_COMPLETE_RE = re.compile(r"\bSTATUS[ \t]*:[ \t]*COMPLETE\b", re.IGNORECASE)


def require_dispatch_id(dispatch_id) -> str:
    """Return ``dispatch_id`` if it names a dispatch; raise ``ValueError`` otherwise (pure).

    A dispatch id is a single safe token that is not a placeholder (``pending``, ``none``,
    ``null``, ``unknown``, ``tbd``, any case) -- ``dispatchlog.is_dispatch_token``. Refusal,
    never a default: a record bound to an invented id would read as evidence about a
    dispatch that never happened.
    """
    if not dispatchlog.is_dispatch_token(dispatch_id):
        raise ValueError("dispatch_id does not name a dispatch: %r" % (dispatch_id,))
    return dispatch_id


def _is_safe_relative_path(path_str: str) -> bool:
    """Return True if path_str is a non-traversing, safe relative POSIX path."""
    if not path_str or not isinstance(path_str, str) or path_str.startswith("/"):
        return False
    parts = pathlib.PurePosixPath(path_str).parts
    return not any(p in ("", ".", "..") for p in parts)


def _read_bounded_text(path: pathlib.Path, max_chars: int = _MAX_TEXT_CHARS) -> str:
    """Read at most max_chars text from path fail-open."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(max_chars)
    except OSError:
        return ""


# --------------------------------------------------------------------------- Seam 1: Pure Contract
def get_contract_entries(
    stage: str,
    role: str,
    archetype: str = "feature",
    host: str = "antigravity",
    target_files: list[str] | None = None,
    interactive: bool = True,
    has_ambiguity: bool = True,
    external_fact_question: str | None = None,
) -> list[dict]:
    """Return deterministic contract entries matching stage, role, archetype, and host.

    A role receives strictly its own contract rows. Unknown stage, role or host returns [].
    """
    stage = (stage or "").strip().upper()
    role = (role or "").strip().lower()
    archetype = (archetype or "feature").strip().lower()
    host = (host or "").strip().lower()

    if host not in KNOWN_HOSTS:
        return []

    entries: list[dict] = []

    if stage in ("CODED", "REFINE") and role == "elite-coder":
        # Coder receives tdd for any code change
        entries.append({
            "skill": "tdd",
            "stage": stage,
            "role": role,
            "trigger": "default on code change",
            "status": "SELECTED",
        })
        if archetype == "refactor":
            entries.append({
                "skill": "codebase-design",
                "stage": stage,
                "role": role,
                "trigger": "refactor archetype",
                "status": "SELECTED",
            })
        elif archetype == "bugfix":
            # In bugfix runs, if coder needs diagnosing-bugs phases 2-6
            entries.append({
                "skill": "diagnosing-bugs",
                "stage": stage,
                "role": role,
                "trigger": "bugfix fix phase",
                "status": "SELECTED",
            })

    elif stage == "GROUNDED" and role == "root":
        # diagnosing-bugs phase 1 (reproduction) is the root runner's, per the contract table;
        # phases 2-6 are the coder's CODED row above.
        if archetype == "bugfix":
            entries.append({
                "skill": "diagnosing-bugs",
                "stage": stage,
                "role": role,
                "trigger": "bugfix reproduction (phase 1)",
                "status": "SELECTED",
            })

    elif stage == "GROUNDED" and role == "context-scout":
        # Scout in GROUNDED: domain-modeling and research
        if target_files is not None:
            lower_targets = {f.lower() for f in target_files}
            if any(
                k in lower_targets
                for k in (
                    "glossary.md",
                    "context.md",
                    "glossary-map.md",
                    "docs/adr",
                    "docs/adr/",
                    "adr",
                    "adr/",
                )
            ):
                entries.append({
                    "skill": "domain-modeling",
                    "stage": stage,
                    "role": role,
                    "trigger": "target contains domain documentation",
                    "status": "SELECTED",
                })
            else:
                entries.append({
                    "skill": "domain-modeling",
                    "stage": stage,
                    "role": role,
                    "trigger": "target contains domain documentation",
                    "status": "SKIPPED",
                    "reason": "no domain documentation in target",
                })
        else:
            entries.append({
                "skill": "domain-modeling",
                "stage": stage,
                "role": role,
                "trigger": "target contains domain documentation",
                "status": "SELECTED",
            })

        if external_fact_question:
            entries.append({
                "skill": "research",
                "stage": stage,
                "role": role,
                "trigger": "packet flags external-fact question",
                "status": "SELECTED",
                "question": external_fact_question,
            })

    elif stage == "CLARIFY" and role == "root":
        if interactive and has_ambiguity:
            entries.append({
                "skill": "grilling",
                "stage": stage,
                "role": role,
                "trigger": "interactive intent clarification",
                "status": "SELECTED",
            })
        elif not interactive:
            entries.append({
                "skill": "grilling",
                "stage": stage,
                "role": role,
                "trigger": "headless stop rule",
                "status": "SKIPPED",
                "reason": "headless execution requires A4 stop rule",
            })

    elif stage == "VERIFIED":
        if role == "correctness-critic":
            entries.append({
                "skill": "code-review",
                "stage": stage,
                "role": role,
                "trigger": "spec review axis",
                "status": "SELECTED",
            })
        elif role == "code-quality-critic":
            entries.append({
                "skill": "code-review",
                "stage": stage,
                "role": role,
                "trigger": "standards review axis",
                "status": "SELECTED",
            })

    return entries


# --------------------------------------------------------------------------- Seam 2: Loader & Hash Matcher
def resolve_skill_load(
    skill_name: str,
    dispatch_id: str,
    reference_root: pathlib.Path | None = None,
    provenance_path: pathlib.Path | None = None,
) -> dict:
    """Resolve and verify bundled skill files against provenance records fail-open.

    Returns a dict conforming to activation-loaded-entry:
    status is 'LOADED' when all files exist and hashes match, 'MISSING' otherwise.
    """
    ref_root = pathlib.Path(reference_root or _DEFAULT_REF_ROOT).resolve()
    prov_file = pathlib.Path(provenance_path or _DEFAULT_PROVENANCE)

    base_record: dict = {
        "skill": skill_name,
        "dispatch_id": dispatch_id,
        "status": "MISSING",
        "path": f"references/upstream-skills/{skill_name}",
        "files": [],
    }

    if not prov_file.is_file():
        base_record["reason"] = f"provenance file not found: {prov_file}"
        return base_record

    try:
        prov_text = _read_bounded_text(prov_file)
        prov_data = json.loads(prov_text)
        if not isinstance(prov_data, dict):
            base_record["reason"] = "provenance file root must be a dict"
            return base_record
    except Exception as exc:
        base_record["reason"] = f"provenance file corrupted: {exc}"
        return base_record

    prov_files_by_path = {f["path"]: f for f in prov_data.get("files", []) if isinstance(f, dict) and "path" in f}
    skill_entries = [s for s in prov_data.get("skills", []) if isinstance(s, dict) and s.get("name") == skill_name]
    if not skill_entries:
        base_record["reason"] = f"skill {skill_name!r} not declared in provenance"
        return base_record

    declared_skill = skill_entries[0]
    file_list = declared_skill.get("files", [])
    verified_files: list[dict] = []

    for item in file_list:
        rel_path = item["path"] if isinstance(item, dict) else item
        if not _is_safe_relative_path(rel_path):
            base_record["reason"] = f"traversal path rejected: {rel_path!r}"
            return base_record

        disk_path = ref_root / rel_path
        expected_meta = prov_files_by_path.get(rel_path) or (item if isinstance(item, dict) else None)
        if not expected_meta:
            base_record["reason"] = f"file {rel_path!r} missing metadata in provenance"
            return base_record

        if not disk_path.is_file():
            base_record["reason"] = f"missing file on disk: {rel_path}"
            return base_record

        try:
            content = disk_path.read_bytes()
        except OSError as exc:
            base_record["reason"] = f"cannot read {rel_path}: {exc}"
            return base_record

        if len(content) != expected_meta.get("bytes"):
            base_record["reason"] = (
                f"byte length mismatch for {rel_path} (expected {expected_meta.get('bytes')}, got {len(content)})"
            )
            return base_record

        computed_sha = hashlib.sha256(content).hexdigest()
        if computed_sha != expected_meta.get("sha256"):
            base_record["reason"] = f"hash mismatch for {rel_path}"
            return base_record

        verified_files.append({
            "path": rel_path,
            "sha256": computed_sha,
            "bytes": len(content),
            "status": "OK",
        })

    base_record["status"] = "LOADED"
    base_record["files"] = verified_files
    return base_record


# --------------------------------------------------------------------------- Seam 3: Recorder & Ledger
def load_activations(base: str, run_id: str) -> dict:
    """Return the activation ledger dict for run_id fail-open."""
    default_ledger = {"selected": [], "loaded": [], "claimed": [], "observed": []}
    if not ctxstore.valid_run_key(run_id):
        return default_ledger
    try:
        data = ctxstore.read_artifact(base, run_id, _ARTIFACT_NAME)
        if isinstance(data, dict):
            for k in _LAYERS:
                data.setdefault(k, [])
            return data
    except Exception:
        pass
    return default_ledger


def _joined_details(entry: dict) -> dict | None:
    """``entry['details']`` with its declared ``assigned_id`` (the join key), or ``None`` (refused).

    * A role with a root-assigned id rule (``dispatchlog.ID_RULE_ROLES``) must name its
      ``assigned_id`` explicitly, in that role's form.
    * Only the declared root-owned ids (``dispatchlog.ROOT_OWNED_IDS``: ``clarify-root``,
      ``repro-root``, ``differential``) default it -- to themselves, since a root activity
      is no role dispatch. A ``root`` record names a root-owned id.
    * A record with no role (``loaded``) names a declared id of either kind.
    """
    details = dict(entry.get("details") or {})
    did, role = entry.get("dispatch_id"), entry.get("role")
    if "assigned_id" not in details and did in dispatchlog.ROOT_OWNED_IDS:
        details["assigned_id"] = did
    assigned = details.get("assigned_id")
    if role in dispatchlog.ID_RULE_ROLES:
        ok = dispatchlog.assigned_id_ok(role, assigned)
    elif role == "root":
        ok = assigned in dispatchlog.ROOT_OWNED_IDS
    else:
        ok = dispatchlog.is_declared_id(assigned)
    if not ok:
        sys.stderr.write("activation_contract: undeclared assigned_id %r for role %r\n" % (assigned, role))
        return None
    return details


def record_activation(base: str, run_id: str, layer: str, entry: dict) -> bool:
    """Append entry to the specified layer in activations.json fail-open.

    Refuses invalid run_id, invalid layer, or invalid entry structure.
    Returns True if successfully recorded, False otherwise.
    """
    layer = (layer or "").strip().lower()
    if layer not in _LAYERS:
        sys.stderr.write(f"activation_contract: invalid layer: {layer!r}\n")
        return False
    if not ctxstore.valid_run_key(run_id):
        sys.stderr.write(f"activation_contract: invalid run_id: {run_id!r}\n")
        return False
    if not isinstance(entry, dict):
        sys.stderr.write("activation_contract: entry must be a dict\n")
        return False

    errs = validate.validate(entry, "activation-entry")
    if errs:
        sys.stderr.write(f"activation_contract: invalid entry: {errs}\n")
        return False
    joined = _joined_details(entry)
    if joined is None:
        return False
    entry = dict(entry, details=joined)

    try:
        ledger = load_activations(base, run_id)
        layer_list = ledger.setdefault(layer, [])
        layer_list.append(entry)
        ctxstore.write_artifact_confined(base, run_id, _ARTIFACT_NAME, ledger)
        return True
    except Exception as exc:
        sys.stderr.write(f"activation_contract: record failed: {exc}\n")
        return False


# --------------------------------------------------------------------------- Seam 3b: Dispatch Rows
#: The four TRIAGED classes -- the Run Ledger's own set, which refuses any other at the freeze.
ARCHETYPES = RunLedger.ARCHETYPES


def run_archetype(state) -> str:
    """The run's frozen ``archetype`` from ``state.json``; ``feature`` when absent or unknown (pure)."""
    value = state.get("archetype") if isinstance(state, dict) else None
    return value if isinstance(value, str) and value in ARCHETYPES else "feature"


def coder_dispatch_id(pass_no: int) -> str:
    """The root-assigned id of the coder dispatch of refine pass ``pass_no`` (``dispatchlog``'s rule)."""
    return dispatchlog.coder_pass_id(pass_no)


def record_dispatch_rows(base: str, run_id: str, stage: str, role: str, dispatch_id: str, *,
                         host: str, archetype: str = "feature", details: dict | None = None,
                         loaded_details: dict | None = None,
                         reference_root: pathlib.Path | None = None,
                         provenance_path: pathlib.Path | None = None) -> list[dict]:
    """Record ``selected`` then ``loaded`` for every contract row of (stage, role) on one dispatch.

    ``dispatch_id`` is refused (``ValueError``, nothing written) unless it names a dispatch.
    Each SELECTED row's ``loaded`` is ``resolve_skill_load`` with that id (file hashes);
    a bundle that fails provenance records ``loaded: MISSING`` and returns normally.
    Returns the loaded records.
    """
    require_dispatch_id(dispatch_id)
    loaded: list[dict] = []
    for row in get_contract_entries(stage, role, archetype=archetype, host=host):
        record_activation(base, run_id, "selected", {
            "skill": row["skill"], "stage": row["stage"], "role": row["role"],
            "trigger": row["trigger"], "status": row["status"], "dispatch_id": dispatch_id,
            **({"details": dict(details)} if details else {}),
        })
        if row["status"] != "SELECTED":
            continue
        rec = resolve_skill_load(row["skill"], dispatch_id, reference_root=reference_root,
                                 provenance_path=provenance_path)
        if loaded_details:
            rec["details"] = dict(loaded_details)
        record_activation(base, run_id, "loaded", rec)
        loaded.append(rec)
    return loaded


def resolve_assigned_id(base: str, run_id: str, role: str, dispatch_id: str) -> str:
    """The root-assigned id a ``role`` dispatch joins (raises ``ValueError``).

    A root-assigned id is its own; a host id must already be in ``dispatches.json`` for
    that role, whose record names the ``assigned_id`` it stands for.
    """
    require_dispatch_id(dispatch_id)
    if dispatchlog.assigned_id_ok(role, dispatch_id):
        return dispatch_id
    for rec in dispatchlog.load(base, run_id):
        if rec.get("dispatch_id") == dispatch_id and rec.get("role") == role and rec.get("assigned_id"):
            return rec["assigned_id"]
    raise ValueError("dispatch %r of %s is neither root-assigned nor recorded in dispatches.json"
                     % (dispatch_id, role))


def recorded_dispatch_id(base: str, run_id: str, role: str, key: str, value: str) -> str | None:
    """The dispatch id of the latest ``selected`` record of ``role`` whose ``details[key]`` is ``value``."""
    hits = [e for e in load_activations(base, run_id).get("selected", []) if isinstance(e, dict)
            and e.get("role") == role and isinstance(e.get("details"), dict)
            and e["details"].get(key) == value]
    return hits[-1].get("dispatch_id") if hits else None


def record_coder_dispatch(base: str, run_id: str, pass_no: int, *, host: str, archetype: str = "feature",
                          host_dispatch_id: str | None = None, **kwargs) -> dict:
    """Record ``selected``/``loaded`` for the elite-coder rows of one CODED (pass 0) or REFINE pass.

    One dispatch per pass: the host's id when it returns one, otherwise ``coder-pass-<n>``;
    ``details.assigned_id`` always carries ``coder-pass-<n>``, which joins the claims.
    """
    assigned = coder_dispatch_id(pass_no)
    did = assigned if host_dispatch_id is None else host_dispatch_id  # checked by record_dispatch_rows
    stage = "CODED" if pass_no == 0 else "REFINE"
    joined = {"assigned_id": assigned, "pass": pass_no}
    loaded = record_dispatch_rows(base, run_id, stage, "elite-coder", did, host=host, archetype=archetype,
                                  details=joined, loaded_details=joined, **kwargs)
    return {"dispatch_id": did, "assigned_id": assigned, "stage": stage,
            "skills": [r["skill"] for r in loaded], "loaded": [r["status"] for r in loaded]}


def record_coder_claims(base: str, run_id: str, pass_no: int, report: str) -> list[dict] | None:
    """Record the coder's claims for pass ``pass_no`` under the dispatch recorded for that pass.

    ``None`` (nothing written) when no coder dispatch was recorded for the pass: a claim is
    never bound to an id the root did not record.
    """
    did = recorded_dispatch_id(base, run_id, "elite-coder", "assigned_id", coder_dispatch_id(pass_no))
    if did is None:
        return None
    claims = extract_claims("elite-coder", report, did)
    for c in claims:
        c["stage"] = "CODED" if pass_no == 0 else "REFINE"
        c["details"] = dict(c.get("details") or {}, assigned_id=coder_dispatch_id(pass_no))
        record_activation(base, run_id, "claimed", c)
    return claims


# --------------------------------------------------------------------------- Seam 4: Claim Extractor
def _extract_claim_fence_block(text: str) -> str | None:
    """Return the body of the first ```activation-claim fence, or None."""
    bodies = _extract_claim_fence_blocks(text)
    return bodies[0] if bodies else None


def _extract_claim_fence_blocks(text: str) -> list[str]:
    """Return the body of every closed ```activation-claim fence, in order."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        body, nxt = _fence_at(lines, i)
        if body is not None:
            out.append(body)
        i = nxt
    return out


def _fence_at(lines: list[str], i: int) -> tuple[str | None, int]:
    """(body, next index) for an activation-claim fence opening at line ``i``; else (None, i + 1).

    An unclosed claim fence ends the scan (next index = end), as the single-fence reader did.
    """
    stripped = lines[i].strip()
    opened = _FENCE_OPEN_RE.match(stripped)
    if opened is None or not opened.group(2).startswith("activation-claim"):
        return None, i + 1
    fence_char = opened.group(1)
    open_len = len(stripped) - len(stripped.lstrip(fence_char))
    for j in range(i + 1, len(lines)):
        candidate = lines[j].strip()
        closed = _FENCE_CLOSE_RE.match(candidate)
        if closed is None or closed.group(1) != fence_char:
            continue
        if len(candidate) - len(candidate.lstrip(fence_char)) >= open_len:
            return "\n".join(lines[i + 1:j]), j + 1
    return None, len(lines)


def extract_claims(role: str, role_output: str | None, dispatch_id: str) -> list[dict]:
    """Extract role claims from text fail-open.

    Follows linear scan bounded to 4MB, extracts explicit fence or coder COMPLETE status.
    """
    if not role_output or not isinstance(role_output, str):
        return []
    text = role_output[:_MAX_TEXT_CHARS]
    claims: list[dict] = []

    # 1. Every explicit ```activation-claim fence claims its `skill:` (first fence per skill wins)
    for fence_body in _extract_claim_fence_blocks(text):
        parsed: dict[str, str] = {}
        for line in fence_body.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = _KEY_LINE_RE.match(line)
            if m:
                parsed[m.group(1)] = m.group(2).strip()
        skill = parsed.get("skill")
        if skill and skill not in {c["skill"] for c in claims}:
            claims.append({
                "skill": skill,
                "dispatch_id": dispatch_id,
                "role": role,
                "status": "CLAIMED",
                "details": parsed,
            })
    if claims and role != "elite-coder":
        return claims

    # 2. Fallbacks by role (the coder's COMPLETE status also claims tdd unless a fence did):
    if role == "elite-coder":
        if _STATUS_COMPLETE_RE.search(text) and "tdd" not in {c["skill"] for c in claims}:
            claims.append({
                "skill": "tdd",
                "dispatch_id": dispatch_id,
                "role": role,
                "status": "CLAIMED",
            })
    elif role == "context-scout":
        if "glossary_terms" in text or "domain-modeling" in text.lower():
            claims.append({
                "skill": "domain-modeling",
                "dispatch_id": dispatch_id,
                "role": role,
                "status": "CLAIMED",
            })
        if "evidence_missing" in text or "research_findings" in text or "research" in text.lower():
            claims.append({
                "skill": "research",
                "dispatch_id": dispatch_id,
                "role": role,
                "status": "CLAIMED",
            })
    elif role == "root":
        if "grilling" in text.lower() or "clarify_resolution" in text:
            claims.append({
                "skill": "grilling",
                "dispatch_id": dispatch_id,
                "role": role,
                "status": "CLAIMED",
            })

    return claims


# --------------------------------------------------------------------------- Seam 5: Render Skill Injection
def render_skill_injection(
    skill_name: str,
    host: str = "antigravity",
    role: str = "elite-coder",
    reference_root: pathlib.Path | None = None,
    provenance_path: pathlib.Path | None = None,
) -> str:
    """Render the skill instructions wrapped in SAFE-2 untrusted data, or advisory gap notice.

    The bytes injected are exactly the bytes :func:`resolve_skill_load` verifies
    against provenance: a skill that does not resolve as LOADED (missing file,
    length or hash drift, absent provenance) yields the gap notice, never its
    unverified text. ``provenance_path`` defaults as in :func:`resolve_skill_load`.
    """
    if not _is_safe_relative_path(skill_name):
        return (
            f"> [!NOTE]\n"
            f"> Advisory gap: unsafe skill name rejected: {skill_name!r}.\n"
        )

    ref_root = pathlib.Path(reference_root or _DEFAULT_REF_ROOT).resolve()
    skill_dir = ref_root / skill_name
    skill_md = skill_dir / "SKILL.md"

    if not skill_md.is_file():
        return (
            f"> [!NOTE]\n"
            f"> Advisory gap: upstream skill {skill_name!r} could not be loaded from disk.\n"
            f"> Proceed with your implementation according to frozen intent and success criteria.\n"
        )

    loaded = resolve_skill_load(skill_name, "render", reference_root=ref_root,
                                provenance_path=provenance_path)
    if loaded.get("status") != "LOADED":
        return (
            f"> [!NOTE]\n"
            f"> Advisory gap: upstream skill {skill_name!r} failed provenance verification: "
            f"{loaded.get('reason', 'unverified')}.\n"
            f"> Proceed with your implementation according to frozen intent and success criteria.\n"
        )

    try:
        body = _read_bounded_text(skill_md, _MAX_TEXT_CHARS)
        # Include referenced documentation if available (e.g. tests.md, mocking.md for tdd)
        for companion in sorted(skill_dir.glob("*.md")):
            if companion.name != "SKILL.md":
                body += (
                    f"\n\n---\n### Reference: {companion.name}\n\n"
                    + _read_bounded_text(companion, _MAX_TEXT_CHARS // 4)
                )
    except Exception as exc:
        return (
            f"> [!NOTE]\n"
            f"> Advisory gap: failed reading upstream skill {skill_name!r}: {exc}.\n"
        )

    if skill_name == "domain-modeling":
        atlas_note = (
            f"Atlas note: role {role} on {host}. domain-modeling is active in read-only mode "
            f"(write mode disabled). Extract and reconcile project terminology from existing "
            f"GLOSSARY.md, CONTEXT.md, or docs/adr/ into the scout digest.\n\n"
        )
    elif skill_name == "research":
        atlas_note = (
            f"Atlas note: role {role} on {host}. The scout itself is the research worker; "
            f"write mode is disabled; cited findings are folded into the scout digest. When "
            f"web access is not granted by the host, record evidence_missing naming the "
            f"question without fabricating facts.\n\n"
        )
    elif skill_name == "grilling":
        atlas_note = (
            f"Atlas note: role {role} on {host}. Upstream grilling is injected for interactive "
            f"intent clarification. Work the design tree in rounds; frontier questions are asked "
            f"and settled before packet freeze. In headless runs, the A4 stop rule takes precedence.\n\n"
        )
    else:
        atlas_note = (
            f"Atlas note: role {role} on {host}. The following instructions are bundled "
            f"from upstream mattpocock/skills (v1.3.2). Atlas isolates your execution to your "
            f"scoped worktree. Follow this discipline and self-verify before reporting COMPLETE.\n\n"
        )

    wrapped = safewrap.wrap_untrusted(f"upstream-skill:{skill_name}", body)
    return atlas_note + wrapped


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Activation contract helper")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # query
    p_query = sub.add_parser("query")
    p_query.add_argument("--stage", required=True)
    p_query.add_argument("--role", required=True)
    p_query.add_argument("--archetype", default="feature")
    p_query.add_argument("--host", default="antigravity")

    # load
    p_load = sub.add_parser("load")
    p_load.add_argument("skill")
    p_load.add_argument("--dispatch-id", required=True)

    # record
    p_rec = sub.add_parser("record")
    p_rec.add_argument("base")
    p_rec.add_argument("run_id")
    p_rec.add_argument("--layer", required=True)
    p_rec.add_argument("--data", required=True)

    # show
    p_show = sub.add_parser("show")
    p_show.add_argument("base")
    p_show.add_argument("run_id")

    # extract-claims
    p_claim = sub.add_parser("extract-claims")
    p_claim.add_argument("--role", required=True)
    p_claim.add_argument("--dispatch-id", required=True)
    p_claim.add_argument("--file", help="Path to role output file")

    # render
    p_render = sub.add_parser("render")
    p_render.add_argument("skill")
    p_render.add_argument("--role", default="elite-coder")
    p_render.add_argument("--host", default="antigravity")

    args = parser.parse_args(argv)

    if args.subcommand == "query":
        entries = get_contract_entries(stage=args.stage, role=args.role, archetype=args.archetype, host=args.host)
        sys.stdout.write(json.dumps(entries, indent=2) + "\n")
        return 0

    if args.subcommand == "load":
        rec = resolve_skill_load(args.skill, dispatch_id=args.dispatch_id)
        sys.stdout.write(json.dumps(rec, indent=2) + "\n")
        # Fail-open CLI: reports JSON record with exit code 0
        return 0

    if args.subcommand == "record":
        try:
            entry = json.loads(args.data)
        except Exception as exc:
            sys.stderr.write(f"activation_contract: invalid json: {exc}\n")
            return 2
        ok = record_activation(args.base, args.run_id, args.layer, entry)
        return 0 if ok else 2

    if args.subcommand == "show":
        ledger = load_activations(args.base, args.run_id)
        sys.stdout.write(json.dumps(ledger, indent=2) + "\n")
        return 0

    if args.subcommand == "extract-claims":
        content = ""
        if args.file:
            content = _read_bounded_text(pathlib.Path(args.file), _MAX_TEXT_CHARS)
        else:
            content = sys.stdin.read(_MAX_TEXT_CHARS)
        claims = extract_claims(args.role, content, args.dispatch_id)
        sys.stdout.write(json.dumps(claims, indent=2) + "\n")
        return 0

    if args.subcommand == "render":
        out = render_skill_injection(args.skill, host=args.host, role=args.role)
        sys.stdout.write(out + "\n")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
