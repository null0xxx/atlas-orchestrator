"""Independent Standards and Spec review contexts for critics (B3, #42).

Provides strict axis-isolated packet assembly for critics, repository standards
discovery with the Fowler code smells baseline, and critic axis verification
recorded to the activation ledger.

Acceptance criteria:
1. Each critic packet contains only its own axis inputs (pinned by test).
2. A critic reporting the wrong axis is recorded as evidence_mismatch and is not
   marked observed.
3. A repository without standards documents reviews against the baseline only and
   records that.
4. Existing schema enforcement and dimension rules still pass.

Four-layer evidence for ``code-review`` (#28 "Activation evidence", gap 1). The upstream
skill's two parallel sub-agents ARE the two Atlas critic dispatches (the spec's role note),
and its own orchestrating half is what this module does deterministically: assemble one
packet per axis and check the axis that comes back. So the root records, per axis critic
dispatch:

* ``selected`` and ``loaded`` at dispatch (:func:`record_critic_dispatch`): the contract
  row, and ``activation_contract.resolve_skill_load`` of the bundled skill with that
  dispatch's id -- the provenance-verified record (file sha256/bytes) of the bytes this
  module implements. ``details.injected`` is ``False`` by design: the upstream text
  describes BOTH axes, so it never enters a critic packet (B10d, #54); each packet keeps
  only its own axis inputs.
* ``claimed`` from the critic's returned object (:func:`record_critic_claim`): the axis
  the critic itself reported, bound to the dispatch recorded at selection. No reported
  axis, or no recorded dispatch, is no claim -- never a defaulted one.
* ``observed`` only from :func:`verify_critic_axis`, keyed on the root-assigned axis id
  :func:`axis_dispatch_id` (``critic-<axis>-pass-<n>``).

The dispatch id of the first three is the host's own id where the host returns one and
the run records it (``dispatchlog``), otherwise the axis id; ``details.axis_dispatch_id``
always carries the axis id, which joins all four layers.

Re-dispatch (B10, #28). The SKILL sanctions ONE re-dispatch of a critic per pass. It is a
dispatch of its own: ``record_critic_dispatch(..., retry=True)`` records its ``selected`` and
``loaded`` under ``axis_dispatch_id(axis, p, retry=True)`` (``critic-<axis>-pass-<n>-retry-1``,
``dispatchlog.critic_retry_id``), refused unless the original's rows exist, no retry's do, and
``dispatches.json`` already holds the retry's dispatch record (record it there FIRST); the
original's rows are never rewritten, and a second set of rows for an id already recorded --
original or retry -- is refused. :func:`current_axis_dispatch_id` is the id the persisted
artifact belongs to -- the retry only when BOTH stores hold it -- and ``claimed``/``observed``
key on it. The artifact's pass stamp stays the pass number: a retry is inside pass ``p``,
so ``critic-stale`` is unchanged.

Review root (#57). A critic that runs in the session cwd is, in an isolated run, sitting
in the main tree, which does not hold the coder's edits: opening "the function a changed
line calls" by its repo-relative path, it reads stale code and misses, or invents, a
defect. So all three critic packets -- the two axis packets and the security packet
(:func:`build_security_packet`) -- carry ``review_root``, the ABSOLUTE path of the tree
the coder wrote to and every deterministic lens read. :func:`critic_review_root` derives
it from the run's persisted ``review_root`` artifact (the Step-3 call site is
``python3 -m scripts.review_axis review-root <base> <key>``); every builder requires it
and refuses a path that is not absolute, so a packet can never carry ``.`` or a path that
would resolve against the critic's own cwd. The root only says where to READ: a defect
location stays repo-relative (:data:`LOCATION_RULE`). Advisory input to a judgment lens;
nothing here feeds ``verdict.merge``/``gate``.
"""
from __future__ import annotations

import os
import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import activation_contract, ctxstore, dispatchlog, safewrap  # noqa: E402

_MAX_STANDARDS_FILE_CHARS = 32 * 1024  # 32KB cap per standards source

#: The one location rule every critic packet states (#69 e1): the Step-3.4 persist block
#: rejects a defect whose location does not open with a changed file
#: (``quality.critic_location_errors``), so the critic is told before its first answer.
#: That includes a requirements-coverage defect the floor located at ``success_criteria[i]``
#: (``reqcoverage``), which a critic confirms with the changed file in front (#69 de C1).
LOCATION_RULE = ("Every defect location must start with the repo-relative path of a file this "
                 "change touched (a path in the diff), optionally followed by :line -- e.g. "
                 "'src/mod.py:42'. A location naming any other file, or no file, is rejected. "
                 "A requirements-coverage or missing-behaviour defect opens with the changed "
                 "file where that criterion belongs, never with the criterion alone -- e.g. "
                 "'src/mod.py (success_criteria[2] not implemented)'.")

#: The two review axes and the critic role the root assigns each one to (#28 "Critic contexts").
AXIS_ROLE: dict[str, str] = {"spec": "correctness-critic", "standards": "code-quality-critic"}
ROLE_AXIS: dict[str, str] = {r: a for a, r in AXIS_ROLE.items()}

#: The critic artifact each lens persists, and the review axis it belongs to (``None``: the
#: security critic has no axis). P1 (B10 diagnosis): this mapping used to live as a dict
#: literal INSIDE the Step-3.4 persist block, keyed on the same ``critic_correctness.json``
#: literal the model is told to replace with "this lens's artifact". Measured on Codex, the
#: model replaced it everywhere, so the security lens mapped to ``spec`` and wrote a false
#: observed ``AXIS_ABSENT`` row on ``critic-spec-pass-0``. Here, in code, no textual
#: substitution of the block's ``NAME`` can change which axis an artifact maps to.
LENS_AXIS: dict[str, str | None] = {
    "critic_correctness.json": "spec",
    "critic_code_quality.json": "standards",
    "critic_security.json": None,
}

FOWLER_SMELL_BASELINE: tuple[dict[str, str], ...] = (
    {"name": "Mysterious Name", "fix": "rename it; if no honest name comes, the design's murky."},
    {"name": "Duplicated Code", "fix": "extract the shared shape, call it from both."},
    {"name": "Feature Envy", "fix": "move the method onto the data it envies."},
    {"name": "Data Clumps", "fix": "bundle them into one type, pass that."},
    {"name": "Primitive Obsession", "fix": "give the concept its own small type."},
    {"name": "Repeated Switches", "fix": "replace with polymorphism, or one map both sites share."},
    {"name": "Shotgun Surgery", "fix": "gather what changes together into one module."},
    {"name": "Divergent Change", "fix": "split so each module changes for one reason."},
    {"name": "Speculative Generality", "fix": "delete it; inline back until a real need shows."},
    {"name": "Message Chains", "fix": "hide the walk behind one method on the first object."},
    {"name": "Middle Man", "fix": "cut it, call the real target direct."},
    {"name": "Refused Bequest", "fix": "drop the inheritance, use composition."},
)

_CANDIDATE_STANDARDS_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "CODING_STANDARDS.md",
    "CONTRIBUTING.md",
    "STYLEGUIDE.md",
    "docs/standards.md",
    "docs/coding_standards.md",
)


# --------------------------------------------------------------------------- Seam 1: Standards Context Discovery
def compute_standards_context(repo_root: pathlib.Path | str) -> dict:
    """Discover repository coding standards and assemble the Fowler smell baseline.

    When no repository standards documents are found, reviews against the baseline
    only (mode='baseline_only'). Discovered files are safely read, bounded to 32KB,
    and wrapped with safewrap.wrap_untrusted (SAFE-2).
    """
    root = pathlib.Path(repo_root).resolve()
    found_sources: list[dict[str, str]] = []
    found_paths: list[str] = []

    # 1. Check fixed candidates
    for cand in _CANDIDATE_STANDARDS_FILES:
        _try_add_standards_file(root, root / cand, cand, found_sources, found_paths)

    # 2. Check docs/standards/ directory if it exists
    docs_standards = root / "docs" / "standards"
    if docs_standards.is_dir() and not docs_standards.is_symlink():
        try:
            for item in sorted(docs_standards.glob("*.md")):
                try:
                    rel_path = str(item.relative_to(root))
                    _try_add_standards_file(root, item, rel_path, found_sources, found_paths)
                except ValueError:
                    continue
        except OSError:
            pass

    mode = "repo_plus_baseline" if found_sources else "baseline_only"
    return {
        "sources": found_sources,
        "source_paths": found_paths,
        "fowler_baseline": [dict(s) for s in FOWLER_SMELL_BASELINE],
        "mode": mode,
    }


def _try_add_standards_file(
    root: pathlib.Path,
    target: pathlib.Path,
    rel_path: str,
    found_sources: list[dict[str, str]],
    found_paths: list[str],
) -> None:
    if not (target.is_file() or target.is_symlink()):
        return
    try:
        resolved = target.resolve()
        if resolved.is_file() and resolved.is_relative_to(root) and rel_path not in found_paths:
            content = _read_bounded(resolved)
            wrapped = safewrap.wrap_untrusted(source=rel_path, body=content)
            found_sources.append({"path": rel_path, "content": wrapped})
            found_paths.append(rel_path)
    except (OSError, ValueError):
        pass


def _read_bounded(path: pathlib.Path, max_chars: int = _MAX_STANDARDS_FILE_CHARS) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(max_chars)
    except OSError:
        return ""


# --------------------------------------------------------------------------- Seam 2: Strict Axis-Isolated Packets
def _packet_review_root(review_root) -> str:
    """``review_root`` as a packet carries it: an absolute path, or ``ValueError`` (pure)."""
    if not isinstance(review_root, str) or not os.path.isabs(review_root):
        raise ValueError("a critic packet's review_root must be an absolute path "
                         "(critic_review_root), not %r" % (review_root,))
    return os.path.normpath(review_root)


def build_spec_packet(
    intent_packet: dict,
    diff: str,
    evidence_slice: dict,
    rubric_slice: str,
    dispatch_id: str = "critic-correctness",
    *,
    review_root: str,
) -> dict:
    """Build the isolated packet for the Spec axis (correctness critic).

    Contains strictly Spec axis inputs: frozen intent, success_criteria, originating
    issue, diff against baseline, correctness rubric lens, and spec evidence slice --
    plus the axis-neutral :data:`LOCATION_RULE` and the absolute ``review_root`` (#57;
    ``ValueError`` when it is not absolute).
    Must never contain repository standards documents or Fowler code smells.
    """
    root = _packet_review_root(review_root)
    intent_pkt = intent_packet or {}
    return {
        "axis": "spec",
        "dispatch_id": str(dispatch_id),
        "intent": str(intent_pkt.get("intent", "")),
        "success_criteria": list(intent_pkt.get("success_criteria", [])),
        "originating_issue": str(intent_pkt.get("originating_issue", "")),
        "diff": str(diff or ""),
        "rubric": str(rubric_slice or ""),
        "det_evidence": dict(evidence_slice or {}),
        "location_rule": LOCATION_RULE,
        "review_root": root,
    }


def build_standards_packet(
    standards_context: dict,
    diff: str,
    evidence_slice: dict,
    rubric_slice: str,
    dispatch_id: str = "critic-code-quality",
    *,
    review_root: str,
) -> dict:
    """Build the isolated packet for the Standards axis (code-quality critic).

    Contains strictly Standards axis inputs: root-computed standards sources plus the
    Fowler baseline, diff against baseline, code-quality rubric lens, and lint evidence slice --
    plus the axis-neutral :data:`LOCATION_RULE` and the absolute ``review_root`` (#57;
    ``ValueError`` when it is not absolute).
    Must never contain frozen intent, success_criteria, or originating issue text.
    """
    root = _packet_review_root(review_root)
    std_ctx = standards_context or {}
    return {
        "axis": "standards",
        "dispatch_id": str(dispatch_id),
        "diff": str(diff or ""),
        "standards_sources": list(std_ctx.get("sources", [])),
        "standards_mode": str(std_ctx.get("mode", "baseline_only")),
        "fowler_baseline": list(std_ctx.get("fowler_baseline", list(FOWLER_SMELL_BASELINE))),
        "rubric": str(rubric_slice or ""),
        "det_evidence": dict(evidence_slice or {}),
        "location_rule": LOCATION_RULE,
        "review_root": root,
    }


def build_security_packet(
    diff: str,
    sast_defects: list,
    rubric_slice: str,
    dispatch_id: str = "critic-security",
    *,
    review_root: str,
) -> dict:
    """Build the isolated packet for the security critic (#57).

    Contains strictly the security lens inputs: diff against baseline, security rubric
    lens and the semgrep floor's ``sast_defects`` (``[]`` when it found nothing or did not
    run) -- plus :data:`LOCATION_RULE` and the absolute ``review_root`` (``ValueError``
    when it is not absolute). It has NO ``axis``: the security critic has no review axis
    (:data:`LENS_AXIS`), and Step 3.4 refuses a security object that reports one. Must
    never contain frozen intent, standards documents or another lens's evidence.
    """
    root = _packet_review_root(review_root)
    return {
        "dispatch_id": str(dispatch_id),
        "diff": str(diff or ""),
        "rubric": str(rubric_slice or ""),
        "det_evidence": {"sast_defects": list(sast_defects or [])},
        "location_rule": LOCATION_RULE,
        "review_root": root,
    }


# --------------------------------------------------------------------------- Seam 2b: The Review Root
def critic_review_root(base_dir: str, run_id: str, cwd: str | None = None) -> str:
    """The absolute review root every critic packet of this run carries (#57).

    Reads the run's persisted ``review_root`` artifact -- the one value CODED wrote to and
    every deterministic lens read -- and anchors a relative value (``.`` interactive, the
    ``.atlas/<run_id>/worktree`` form of an isolated run) on ``cwd``, by default the
    process cwd: the same directory every Step-1/Step-2 block resolves it against. An
    empty artifact is ``.``, exactly as those blocks read it. The result is lexical
    (normalised, symlinks not resolved) and its existence is not checked.

    Refused (``ValueError``): a run with NO persisted root -- never defaulted to ``.``,
    which in an isolated run is the main tree this exists to keep critics out of -- an
    artifact reached through a symlink or that is not a regular file (the confined read), a
    root holding a control character, and a ``cwd`` that is not absolute.
    """
    try:
        raw = ctxstore.read_artifact_confined(base_dir, run_id, "review_root")
    except OSError as exc:
        raise ValueError("run %r has no readable review_root artifact (%s): the pre-CODE gate "
                         "persists it; never assume '.'" % (run_id, exc.__class__.__name__)) from exc
    root = raw.strip() or "."
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in root):
        raise ValueError("review_root of run %r holds a control character" % (run_id,))
    anchor = os.getcwd() if cwd is None else str(cwd)
    if not os.path.isabs(anchor):
        raise ValueError("the review_root anchor must be an absolute directory, not %r" % (anchor,))
    return os.path.normpath(os.path.join(anchor, root))


# --------------------------------------------------------------------------- Seam 3: Axis Verification & Ledger
def verify_critic_axis(
    critic_obj: dict,
    expected_axis: str,
    dispatch_id: str,
    run_id: str,
    base_dir: str = ".atlas",
    role: str = "",
    artifact: str = "",
) -> dict:
    """Verify critic's self-reported axis against the expected axis for this dispatch.

    Records the result in the activation ledger (.atlas/<run_id>/activations.json) under
    the 'observed' layer. If the axis matches, records status='OBSERVED'. If mismatched,
    records status='EVIDENCE_MISMATCH' and is not marked OBSERVED. If absent, records
    status='AXIS_ABSENT' and is not marked OBSERVED.

    Refused (``ValueError``, nothing written): an ``expected_axis`` that is not a review
    axis, a ``role`` other than that axis's role, and an ``artifact`` that :data:`LENS_AXIS`
    maps to a different axis (P1: an observed row is evidence about ONE dispatch, so it must
    never be written for a dispatch the inputs do not agree on).
    """
    expected = (expected_axis or "").strip().lower()
    if expected not in AXIS_ROLE:
        raise ValueError("not a review axis: %r" % (expected_axis,))
    axis_role = AXIS_ROLE[expected]
    if role and role != axis_role:
        raise ValueError("role %r disagrees with the %s axis's role %r" % (role, expected, axis_role))
    if artifact and LENS_AXIS.get(artifact, "") != expected:
        raise ValueError("artifact %r is not the %s axis's artifact" % (artifact, expected))
    default_role = axis_role

    base_entry = {
        "skill": "code-review",
        "stage": "VERIFIED",
        "role": default_role,
        "trigger": f"{expected} review axis",
        "dispatch_id": str(dispatch_id),
        # the axis verifier keys on the root-assigned axis id; it is also the join key
        "details": {"assigned_id": str(dispatch_id)},
    }

    if not isinstance(critic_obj, dict):
        raw_axis = None
    else:
        raw_axis = critic_obj.get("axis")

    if raw_axis is None:
        # Critic emitted no axis field
        entry = {
            **base_entry,
            "status": "AXIS_ABSENT",
            "expected_axis": expected,
            "reason": "critic emitted no axis field",
        }
        activation_contract.record_activation(base_dir, run_id, "observed", entry)
        return {"ok": False, "status": "AXIS_ABSENT", "expected_axis": expected}

    reported = str(raw_axis).strip().lower()
    if reported == expected:
        entry = {
            **base_entry,
            "status": "OBSERVED",
            "axis": expected,
        }
        activation_contract.record_activation(base_dir, run_id, "observed", entry)
        return {"ok": True, "status": "OBSERVED", "axis": expected}
    else:
        entry = {
            **base_entry,
            "status": "EVIDENCE_MISMATCH",
            "expected_axis": expected,
            "reported_axis": reported,
            "reason": f"expected axis '{expected}', critic reported '{reported}'",
        }
        activation_contract.record_activation(base_dir, run_id, "observed", entry)
        return {
            "ok": False,
            "status": "EVIDENCE_MISMATCH",
            "expected_axis": expected,
            "reported_axis": reported,
        }


# --------------------------------------------------------------------------- Seam 4: Dispatch Activation Records
def axis_dispatch_id(axis: str, pass_no: int, retry: bool = False) -> str:
    """The root-assigned id of an axis critic dispatch, ``critic-<axis>-pass-<n>`` (pure).

    ``retry`` names the pass's one sanctioned re-dispatch, ``critic-<axis>-pass-<n>-retry-1``.
    """
    if axis not in AXIS_ROLE:
        raise ValueError("not a review axis: %r" % (axis,))
    if not isinstance(pass_no, int) or isinstance(pass_no, bool) or pass_no < 0:
        raise ValueError("refine pass must be a non-negative int: %r" % (pass_no,))
    original = f"critic-{axis}-pass-{pass_no}"
    return dispatchlog.critic_retry_id(original) if retry else original


def _selected_axis_ids(base_dir: str, run_id: str, role: str) -> list:
    return [e["details"].get("axis_dispatch_id")
            for e in activation_contract.load_activations(base_dir, run_id).get("selected", [])
            if isinstance(e, dict) and e.get("skill") == "code-review" and e.get("role") == role
            and isinstance(e.get("details"), dict)]


def _dispatch_recorded(base_dir: str, run_id: str, role: str, assigned_id: str) -> bool:
    """True iff ``dispatches.json`` holds a ``role`` record joining ``assigned_id`` (unreadable: False)."""
    try:
        records = dispatchlog.load(base_dir, run_id)
    except (OSError, ValueError):
        return False
    return any(r.get("role") == role and r.get("assigned_id") == assigned_id for r in records)


def current_axis_dispatch_id(base_dir: str, run_id: str, axis: str, pass_no: int) -> str:
    """The axis id the critic artifact of ``pass_no`` belongs to.

    The retry id only when BOTH stores hold the retry -- its ``dispatches.json`` record and
    its ``selected`` rows -- otherwise the original id: an activation is never bound to a
    dispatch with no record. Only the two review axes have one: any other axis (the
    security critic has none) is refused with ``ValueError``.
    """
    if axis not in AXIS_ROLE:
        raise ValueError("not a review axis: %r" % (axis,))
    role = AXIS_ROLE[axis]
    retry = axis_dispatch_id(axis, pass_no, retry=True)
    if (retry in _selected_axis_ids(base_dir, run_id, role)
            and _dispatch_recorded(base_dir, run_id, role, retry)):
        return retry
    return axis_dispatch_id(axis, pass_no)


def record_critic_dispatch(
    base_dir: str,
    run_id: str,
    role: str,
    pass_no: int,
    *,
    host: str,
    archetype: str = "feature",
    host_dispatch_id: str | None = None,
    reference_root: pathlib.Path | None = None,
    provenance_path: pathlib.Path | None = None,
    retry: bool = False,
) -> dict:
    """Record ``selected`` then ``loaded`` for one axis critic dispatch (see module docstring).

    Refuses (``ValueError``, nothing written) a role that is not an axis critic and a
    ``host_dispatch_id`` that does not name a dispatch. A bundle that fails provenance
    records ``loaded: MISSING`` and returns normally (advisory, fail-open). A second set of
    rows for an axis id already recorded (original or retry) is refused. ``retry`` records
    the pass's one sanctioned re-dispatch under its own id; it is refused unless the
    original's rows exist and ``dispatches.json`` already holds the retry's record.
    """
    axis = ROLE_AXIS.get(role)
    if axis is None:
        raise ValueError("not a review-axis critic: %r" % (role,))
    axis_id = axis_dispatch_id(axis, pass_no, retry=retry)
    recorded = _selected_axis_ids(base_dir, run_id, role)
    if axis_id in recorded:
        raise ValueError("%s dispatch %r is already recorded: one original and one re-dispatch "
                         "per critic per pass" % (role, axis_id))
    if retry:
        if axis_dispatch_id(axis, pass_no) not in recorded:
            raise ValueError("retry %r has no original %s dispatch recorded" % (axis_id, role))
        if not _dispatch_recorded(base_dir, run_id, role, axis_id):
            raise ValueError("retry %r has no dispatches.json record yet: record the re-dispatch "
                             "with `dispatchlog record --assign --retry` first" % (axis_id,))
    did = axis_id if host_dispatch_id is None else host_dispatch_id  # checked by record_dispatch_rows
    joined = {"axis": axis, "axis_dispatch_id": axis_id, "assigned_id": axis_id}
    loaded = activation_contract.record_dispatch_rows(
        base_dir, run_id, "VERIFIED", role, did, host=host, archetype=archetype, details=joined,
        loaded_details=dict(joined, injected=False),
        reference_root=reference_root, provenance_path=provenance_path)
    rows = activation_contract.get_contract_entries("VERIFIED", role, archetype=archetype, host=host)
    loaded_status = loaded[-1]["status"] if loaded else None
    return {"dispatch_id": did, "axis_dispatch_id": axis_id, "axis": axis,
            "skills": [r["skill"] for r in rows], "loaded_status": loaded_status}


def record_critic_claim(base_dir: str, run_id: str, role: str, pass_no: int, critic_obj) -> dict | None:
    """Record the axis the critic reported as ``claimed`` on its recorded dispatch.

    Returns the claimed entry, or ``None`` (nothing written) when the critic reported no
    axis or no ``selected`` record names this role's dispatch for ``pass_no``.
    """
    axis = ROLE_AXIS.get(role)
    if axis is None:
        raise ValueError("not a review-axis critic: %r" % (role,))
    reported = critic_obj.get("axis") if isinstance(critic_obj, dict) else None
    if not isinstance(reported, str) or not reported.strip():
        return None
    axis_id = current_axis_dispatch_id(base_dir, run_id, axis, pass_no)
    ledger = activation_contract.load_activations(base_dir, run_id)
    bound = [e for e in ledger.get("selected", []) if isinstance(e, dict)
             and e.get("skill") == "code-review" and e.get("role") == role
             and isinstance(e.get("details"), dict) and e["details"].get("axis_dispatch_id") == axis_id]
    if not bound:
        return None
    entry = {
        "skill": "code-review", "stage": "VERIFIED", "role": role, "status": "CLAIMED",
        "dispatch_id": bound[-1]["dispatch_id"], "axis": reported.strip().lower(),
        "details": {"axis_dispatch_id": axis_id, "assigned_id": axis_id},
    }
    if not activation_contract.record_activation(base_dir, run_id, "claimed", entry):
        return None
    return entry


#: The ``<lens>`` token of the Step-3.4 scratch path ``/tmp/atlas-<run>-<lens>.raw.json`` and
#: the artifact that lens persists. P1 follow-up: the block used to carry BOTH the path and a
#: ``NAME`` literal, two lens-specific tokens nothing bound together -- measured, changing
#: only ``NAME`` stored the correctness critic's judgment as ``critic_security.json``. The
#: artifact is now derived from the path, so the path is the block's one lens token.
RAW_LENS_ARTIFACT: dict[str, str] = {
    "correctness": "critic_correctness.json",
    "code_quality": "critic_code_quality.json",
    "security": "critic_security.json",
}


def critic_artifact_from_raw(raw_path) -> str:
    """The critic artifact a Step-3.4 scratch path belongs to (pure).

    The basename must be ``atlas-<run>-<lens>.raw.json`` with ``<lens>`` a key of
    :data:`RAW_LENS_ARTIFACT`; anything else is ``ValueError`` -- never a default lens.
    """
    name = pathlib.PurePath(str(raw_path)).name
    if name.startswith("atlas-") and name.endswith(".raw.json"):
        stem = name[:-len(".raw.json")]
        for lens, artifact in RAW_LENS_ARTIFACT.items():
            if stem.endswith("-" + lens) and len(stem) > len("atlas-") + len(lens):
                return artifact
    raise ValueError("scratch path %r names no critic lens: expected atlas-<run>-<lens>.raw.json "
                     "with <lens> one of %s" % (name, "/".join(RAW_LENS_ARTIFACT)))


def _reported_axis(critic_obj) -> str | None:
    """The critic's self-reported axis, normalised; ``None`` when it reported none."""
    if not isinstance(critic_obj, dict) or critic_obj.get("axis") is None:
        return None
    return str(critic_obj["axis"]).strip().lower()


def lens_axis_error(artifact: str, critic_obj) -> str | None:
    """Why ``critic_obj`` must not be persisted as ``artifact``, or ``None`` (pure).

    The self-reported axis must EQUAL :data:`LENS_AXIS` ``[artifact]``, absence included:
    every host's correctness and code-quality role requires ``"axis": "spec"`` /
    ``"axis": "standards"`` and the security role reports none, so an object with no axis is
    valid ONLY on the security lens, and every cross-lens misroute disagrees somewhere.
    Measured on review (P1): without the absence rule the security body written to the
    correctness path persisted as ``critic_correctness.json`` and replaced a CRITICAL with a
    clean verdict -- a full false green. The message blames the routing, because that is what
    went wrong: the critic whose path it is did not write this body.
    """
    if artifact not in LENS_AXIS:
        return "not a critic artifact: %r" % (artifact,)
    reported = _reported_axis(critic_obj)
    expected = LENS_AXIS[artifact]
    if reported == expected:
        return None
    return ("%s was handed a body reporting %s, but this lens's critic always reports %s: the "
            "body most likely came from ANOTHER lens's critic and the root misrouted it to this "
            "path. Fix the routing (each critic's own final message to its own <lens> path); "
            "this lens's critic is not at fault"
            % (artifact, "no axis" if reported is None else "axis %r" % reported,
               "no axis" if expected is None else "axis %r" % expected))


def record_critic_axis(base_dir: str, run_id: str, artifact: str, pass_no: int,
                       critic_obj) -> dict | None:
    """Claim and verify the axis of one persisted critic artifact (the Step-3.4 call site).

    The axis is :data:`LENS_AXIS` ``[artifact]`` -- a code constant, never a mapping the SKILL
    block carries -- so no edit of the block can move an artifact onto another lens's
    dispatch (P1). Refused (``ValueError``, nothing written): an artifact that is not a critic
    lens, and a security object that reports an axis at all (it was produced for an axis lens,
    and there is no security dispatch to bind it to). A clean security object records nothing
    (``None``). Otherwise: ``claimed`` (:func:`record_critic_claim`) then ``observed``
    (:func:`verify_critic_axis`) on :func:`current_axis_dispatch_id`; returns the verifier's
    result -- a wrong axis on an axis lens is still RECORDED as ``EVIDENCE_MISMATCH`` (B3
    criterion 2), and refusing to persist it is the caller's job (:func:`lens_axis_error`).
    Advisory: nothing here feeds ``verdict.merge``/``gate``.
    """
    if artifact not in LENS_AXIS:
        raise ValueError("not a critic artifact: %r" % (artifact,))
    axis = LENS_AXIS[artifact]
    if axis is None:
        if _reported_axis(critic_obj) is not None:
            raise ValueError(lens_axis_error(artifact, critic_obj))
        return None
    role = AXIS_ROLE[axis]
    record_critic_claim(base_dir, run_id, role, pass_no, critic_obj)
    aid = current_axis_dispatch_id(base_dir, run_id, axis, pass_no)
    return verify_critic_axis(critic_obj, axis, aid, run_id, base_dir=base_dir, role=role,
                              artifact=artifact)


# --------------------------------------------------------------------------- CLI
def main(argv=None) -> int:
    """CLI: ``review-root <base> <key>`` prints the absolute review root of a run (#57).

    The Step-3 call site: the one line it prints is the ``review_root`` of all three
    critic packets. ``key`` must be a ``ctxstore.valid_run_key`` (a run id or session
    handle, or a weave node key). Exit 2, with nothing on stdout, on bad usage, an unsafe
    key, or a run whose root cannot be read (:func:`critic_review_root`).
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3 or args[0] != "review-root":
        sys.stderr.write("usage: python3 -m scripts.review_axis review-root <base> <key>\n")
        return 2
    _, base, key = args
    if not ctxstore.valid_run_key(key):
        sys.stderr.write("review_axis: unsafe run key: %r\n" % (key,))
        return 2
    try:
        root = critic_review_root(base, key)
    except ValueError as exc:
        sys.stderr.write("review_axis: %s\n" % exc)
        return 2
    sys.stdout.write(root + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
