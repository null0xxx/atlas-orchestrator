"""Pure synthesis of the deterministic floor's blocking defects (SKILL Step 4).

Every ``verdict.gate`` failure condition MUST also become a blocking defect inside
``merged_critic.json`` — otherwise ``should_refine``/``final_status`` (which read
ONLY the merged critic) disagree with ``gate``, and a run can ship a false
``VERIFIED`` while the fallible critics emit nothing. That marshalling lived as
inline heredoc text in the SKILL's Step 4+5 block, retyped by the model on every
run; a single dropped ``+=`` line silently deleted a whole floor lens with
nothing detecting it. Hoisting it here — Step 4+5 now CALLS this module — makes
floor completeness a ``make ci`` invariant instead of a per-run transcription
lottery.

INVARIANTS THIS MODULE PRESERVES
- ``scripts/verdict.py`` is FROZEN and is not modified: this module only ever
  ADDS entries to the ``script_defects`` list handed to the pure ``verdict.merge``.
- The P3 advisory firewall: ``lintlens_advisory`` is DELIBERATELY never merged and
  never reaches ``gate_results`` (the SKILL Step 4+5 firewall comments). Advisory lint
  can never block.
- No I/O, no subprocess, no clock: importing this module has zero side effects.
- Every ``category`` this module synthesises BEFORE validation (``DOES-IT-RUN``,
  ``CODE-QUALITY``, ``CORRECTNESS``, ``SECURITY``) is a member of
  ``rubric.DIMENSIONS``, because ``quality.enforce_critic_schema`` rejects any
  other category — a defect this module invents with an off-rubric category would
  fail schema validation downstream instead of blocking the run. The lone
  ``"SCHEMA"`` category, inside ``merge_and_validate``, is appended AFTER
  validation (exactly as the SKILL does), so it is never itself validated.
"""
from __future__ import annotations

import json

from scripts import quality, verdict
from scripts.rubric import BLOCKING as _BLOCKING_SEV, DIMENSIONS as _DIMENSIONS

# Mandatory evidence keys that ARE defect lists: collected AND absence-checked.
# The pre-floorsynth SKILL read these with ``ev[...]`` and died on absence.
MANDATORY_EVIDENCE_KEYS: tuple[str, ...] = (
    "lint_defects",
    "reqcoverage_defects",
    "pathcheck_defects",
)
# Mandatory evidence keys that are NOT defect lists. They are absence-checked but
# never collected: ``docs_clean`` is a bool whose safe default (``True``) would
# otherwise make a dropped line in the Step-2 evidence literal fail OPEN on the docs
# floor, where the pre-floorsynth SKILL died with a ``KeyError`` and wrote nothing.
# (An absent ``runcheck`` needs no entry here: ``synth_runcheck({})`` synthesises its
# CRITICAL, so that key already fails CLOSED.)
MANDATORY_FLAG_KEYS: tuple[str, ...] = ("docs_clean",)
# Evidence keys this module reads with ``ev.get(...) or []`` — absence is legitimate
# for an evidence file written by an older plugin version.
OPTIONAL_EVIDENCE_KEYS: tuple[str, ...] = (
    "sast_defects",
    "astlens_defects",
    "syntaxlens_defects",
)


def script_defects_from(evidence: dict) -> list[dict]:
    """The deterministic lens defect-lists, in the SKILL's Step 4+5 fold order.

    ``lintlens_advisory`` is never included (the P3 firewall). A key in
    ``MANDATORY_EVIDENCE_KEYS`` **or** ``MANDATORY_FLAG_KEYS`` that is absent OR
    ``None`` yields one blocking ``evidence-incomplete`` defect rather than raising
    or — far worse — silently contributing nothing. Only the former are COLLECTED;
    the flag keys are absence-checked here and consumed elsewhere (``docs_clean`` by
    ``synth_docs``), because they are not defect lists.

    The test is ``is None``, never falsiness, and that is load-bearing for both kinds.
    For a defect list it subsumes absence: a present-but-NULL key contributes nothing
    through ``ev.get(key) or []``, so a mere key-presence check would report complete
    evidence for a lens that never ran (fail-OPEN), where the pre-floorsynth SKILL
    raised a ``TypeError`` and wrote no ``merged_critic.json`` at all (fail-CLOSED).
    For ``docs_clean`` the SKILL reads ``ev.get("docs_clean", True)``, so an absent
    key would default the docs floor to CLEAN (fail-OPEN) where the old block died
    with a ``KeyError`` — while ``False`` is the legitimate DIRTY-docs value that a
    falsiness test would mislabel as missing evidence.
    """
    ev = evidence or {}
    out: list[dict] = []
    for key in MANDATORY_EVIDENCE_KEYS + OPTIONAL_EVIDENCE_KEYS:
        out += list(ev.get(key) or [])
    missing = [k for k in MANDATORY_EVIDENCE_KEYS + MANDATORY_FLAG_KEYS if ev.get(k) is None]
    if missing:
        # ACCUMULATE, never replace: a present CRITICAL must not be swallowed by the
        # report that a sibling key was absent or NULL.
        out.append({
            "id": "evidence-incomplete",
            "category": "DOES-IT-RUN",
            "severity": "CRITICAL",
            "location": "det_evidence.json",
            "fix": "ORCHESTRATOR ACTION — not a coder task: re-run the deterministic "
                   "lenses; absent or NULL evidence key(s): " + ", ".join(sorted(missing)),
        })
    return out


# The coder-facing ``fix`` texts of the ``runcheck`` defect. All are CONSTANT
# templates: the fix reaches the coder as a TRUSTED instruction, so
# ``synth_runcheck`` picks among them from the rc dict's own result fields alone —
# never from ``verify_cmd`` and never from ``stdout_tail``/``stderr_tail``, which are
# the target's bytes (pinned by tests/test_floorsynth.py, benign vs hostile input).
# The only value ever formatted in is a limit (MB or seconds), and only after
# ``_positive_int`` has proved it a plain positive ``int``.
_RUNCHECK_FIX = "make build+tests green: exit 0, test_count>0, new/changed tests collected"
# #67: the kernel confirmed the scope's own limit was reached and a process OOM-killed.
_RUNCHECK_FIX_CAP_MEMORY = (
    "verify_cmd exceeded %s: the kernel OOM-killed part of its process tree, so "
    "the run ended with no usable test result. Reduce the suite's peak memory "
    "(fewer parallel workers, smaller fixtures or data) until it fits under the "
    "cap; re-running it unchanged will be killed again. Then " + _RUNCHECK_FIX
)
# #67: the run was killed while the cap was active, but the kernel did not confirm
# the cap's own limit (an OOM kill the scope's limit did not cause, systemd's
# Result=oom-kill alone, or a signal death with no output and the counter
# unreadable). A host-wide OOM kill or an external SIGTERM looks the same, so the
# text says "probably" and keeps the ordinary instruction.
_RUNCHECK_FIX_CAP_MEMORY_PROBABLE = (
    "verify_cmd was probably killed by %s: it was killed while the cap was active, "
    "but the kernel did not confirm that the cap itself was reached (a host-wide "
    "out-of-memory kill or an external signal looks the same). If the suite is "
    "memory-heavy, reduce its peak memory (fewer parallel workers, smaller fixtures "
    "or data). Then " + _RUNCHECK_FIX
)
# #67: the harness killed the process tree at the wall-clock budget.
_RUNCHECK_FIX_TIMEOUT = (
    "verify_cmd exceeded %s and its process tree was killed. Make the suite "
    "finish well inside the budget (narrow what it runs, remove hangs and sleeps, "
    "speed up slow fixtures). Then " + _RUNCHECK_FIX
)
# The phrases formatted into the three templates above: the limit from the rc
# dict when ``_positive_int`` accepts it, else the generic phrase.
_MEM_CAP_PHRASE = "the %d MB resident-memory cap"
_MEM_CAP_PHRASE_GENERIC = "the resident-memory cap"
_TIMEOUT_PHRASE = "the %d s wall-clock budget"
_TIMEOUT_PHRASE_GENERIC = "the wall-clock budget"
# #66: a run that EXITED 0 yet counted no passing test (test_count=0) is a
# different problem from a failing build. ``runsignal.count`` counts PASSED tests
# only, so this shape covers two cases the rc dict cannot tell apart: output that
# held no test summary the run recognizer could read, and a summary that was read
# but counted no passes (failures or "no tests ran" behind a masked exit, e.g.
# ``pytest -q || true``). The text names both, and rules out the one shortcut a
# coder might take, which would be a fabricated pass.
_RUNCHECK_FIX_EXIT0_NO_PASS_COUNTED = (
    "verify_cmd exited 0 but no passing test was counted (test_count=0): either "
    "its output held no test summary the run recognizer could read, or the "
    "summary it printed counted no passes (failures, no tests ran, or a masked "
    "exit), so fix any failing tests and run the suite through a recognised "
    "runner with its standard summary output, making sure the new/changed tests "
    "are collected; do not echo or fake a summary line"
)


def _positive_int(value: object) -> int | None:
    """``value`` iff it is a plain ``int`` (never a ``bool``) above zero, else ``None``."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _limit_phrase(value: object, phrase: str, generic: str) -> str:
    """``phrase`` with ``value`` formatted in, or ``generic`` when it is not a valid limit."""
    limit = _positive_int(value)
    return generic if limit is None else phrase % limit


def _runcheck_fix(rc: dict) -> str:
    """Choose the ``fix`` text of a non-green ``rc`` from its result fields only.

    In order: a memory-cap kill (``cap_exceeded == proccap.CAP_MEMORY``; CONFIRMED
    only when ``cap_evidence == proccap.CAP_EVIDENCE_OOM_KILL``, every other
    evidence value reads "probably" — the vocabulary is proccap's, so a changed
    value there cannot silently drop this text to a weaker one), a
    wall-clock kill (``timed_out is True``), the #66 exit-0 shape (``ok``,
    ``returncode == 0``, no passing test counted), else the original text. ``ok``
    alone already excludes a timeout (runcheck defines it as returncode 0 and not
    timed out); the ``returncode == 0`` clause is a deliberate guard for an rc dict
    that carries ``ok`` but lacks ``returncode``, which keeps the original text.
    """
    from scripts import proccap

    if rc.get("cap_exceeded") == proccap.CAP_MEMORY:
        cap = _limit_phrase(rc.get("mem_limit_mb"), _MEM_CAP_PHRASE, _MEM_CAP_PHRASE_GENERIC)
        if rc.get("cap_evidence") == proccap.CAP_EVIDENCE_OOM_KILL:
            return _RUNCHECK_FIX_CAP_MEMORY % cap
        return _RUNCHECK_FIX_CAP_MEMORY_PROBABLE % cap
    if rc.get("timed_out") is True:
        return _RUNCHECK_FIX_TIMEOUT % _limit_phrase(
            rc.get("timeout_s"), _TIMEOUT_PHRASE, _TIMEOUT_PHRASE_GENERIC)
    exit0_no_pass_counted = (bool(rc.get("ok")) and rc.get("returncode") == 0
                             and not rc.get("test_count"))
    if exit0_no_pass_counted:
        return _RUNCHECK_FIX_EXIT0_NO_PASS_COUNTED
    return _RUNCHECK_FIX


def synth_runcheck(rc: dict, verify_cmd: str = "") -> list[dict]:
    """Mirror ``gate``'s runcheck condition as a blocking defect (SKILL Step 4+5).

    Whether a defect is produced is decided by ``runcheck.green`` alone; the rc
    fields only choose WHICH constant ``fix`` text explains it (``_runcheck_fix``),
    so the cap-kill and timeout texts of #67 change no result's colour and no
    defect's id, category, severity or location. ``verify_cmd`` reaches only the
    ``location``, never the ``fix``.
    """
    from scripts import runcheck

    rc = rc or {}
    if runcheck.green(rc):
        return []
    return [{
        "id": "runcheck",
        "category": "DOES-IT-RUN",
        "severity": "CRITICAL",
        "location": "verify_cmd (%s)" % (verify_cmd or ""),
        "fix": _runcheck_fix(rc),
    }]


def synth_docs(docs_clean: bool) -> list[dict]:
    """Mirror ``gate``'s ``docs_clean`` condition as a blocking defect (SKILL Step 4+5)."""
    if docs_clean:
        return []
    return [{
        "id": "docs-naming",
        "category": "CODE-QUALITY",
        "severity": "CRITICAL",
        "location": "changed .md docs",
        "fix": "fix artifact naming / inventory-drift so check_artifact_naming passes",
    }]


# (artifact basename, the rubric dimension that artifact's critic owns).
# The SKILL's Step 4+5 critic read loop iterates exactly these, in this order.
CRITIC_ARTIFACTS: tuple[tuple[str, str], ...] = (
    ("critic_correctness.json", "CORRECTNESS"),
    ("critic_code_quality.json", "CODE-QUALITY"),
    ("critic_security.json", "SECURITY"),
)

# Defect ids naming ORCHESTRATOR work. The REFINE loop hands CRITICAL/HIGH `fix`
# strings to the CODER as trusted instructions (the SKILL's REFINE `True` branch),
# and in interactive mode .atlas/ sits inside the coder's writable root
# (SKILL.md:328) — so a fix telling the coder to "persist the critic JSON" would
# invite the LLM under review to author gate input. These ids are never coder tasks.
ORCHESTRATOR_DEFECT_IDS: frozenset[str] = frozenset(
    {"evidence-incomplete", "critic-schema", "stale-verdict", "refine-skipped"}
    | {"critic-missing:%s" % d.lower() for _n, d in CRITIC_ARTIFACTS}
    | {"dimension-dissent:%s" % d.lower() for _n, d in CRITIC_ARTIFACTS}
    | {"critic-stale:%s" % d.lower() for _n, d in CRITIC_ARTIFACTS}
)


def empty_diff_defect(diff: str) -> list[dict]:
    """A captured diff with no content is a BLOCKING CORRECTNESS defect.

    Without this, a run whose coder wrote nothing ships a false ``VERIFIED``:
    ``runsignal.count`` (``scripts/runsignal.py:474-502``) derives
    ``new_tests_collected`` purely from the runner's own output and never sees the
    diff, so an already-green suite satisfies ``runcheck.green``; and
    ``reqcoverage``'s "no diff token overlaps criterion" signal is MEDIUM/
    REQUIREMENTS-COVERAGE, which blocks neither ``gate`` (CRITICAL/HIGH only) nor
    the V7 refine rule (CORRECTNESS/SECURITY only). Category CORRECTNESS is chosen
    deliberately: it is schema-valid AND it fires V7, so an empty diff drives one
    re-attempt rather than only a red label.

    This id is deliberately NOT in ``ORCHESTRATOR_DEFECT_IDS``: producing the change
    IS the coder's job, so REFINE correctly hands this ``fix`` to the coder as a
    trusted instruction. Because of that, the ``fix`` names ONLY coder work and never
    ``review_root`` — that value is the ``cwd`` for both ``difftool.capture`` and
    ``runcheck.run`` and, interactively, is persisted inside the coder's own writable
    root (``skills/atlas/SKILL.md:313``, ``:328``), i.e. it is gate input the LLM under
    review must never be told to inspect or adjust. The orchestrator-side possibility
    that ``review_root`` pointed at the wrong tree is carried by ``location`` instead,
    which OUTPUT shows to the human and REFINE never sends.
    """
    if (diff or "").strip():
        return []
    return [{
        "id": "empty-diff",
        "category": "CORRECTNESS",
        "severity": "CRITICAL",
        "location": "diff.patch (captured from review_root)",
        "fix": "no change was produced under scope_paths — implement the task by editing the "
               "files under scope_paths; an empty diff satisfies no acceptance criterion",
    }]


# Legitimate tool residue a verification run regenerates OUTSIDE scope_paths on
# honest runs (challenge fold T2-F1): the coder runs the suite, pytest/py/coverage
# drop their caches next to the code, and without this set each file below fires a
# blocking defect the coder can only clear by deleting files runcheck then
# regenerates — a manufactured, never-resolvable RED. This set is DELIBERATELY
# BROADER than the invisibility class ``--exclude-standard`` already accepts, in
# two named ways: (1) it also hides TRACKED files under residue names (a checked-in
# ``build`` script, a JS project shipping ``dist/`` as source) — narrowing to
# untracked-only would manufacture a RED on honest runs whose build regenerates
# TRACKED generated files under residue names (committed codegen); and (2) the
# ``.coverage*`` prefix also hides unignored untracked names like
# ``lib/.coverage-evil.py``. The trade-off is conscious: a deceptive coder gains a
# small set of named hiding places (all of which runcheck still EXECUTES), in
# exchange for never manufacturing a RED on an honest repository — the governing
# rule of this program.
_RESIDUE_SEGMENTS: frozenset[str] = frozenset({
    ".atlas", ".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache",
    ".tox", ".nox", ".venv", "venv", "node_modules", "dist", "build",
    "target", "htmlcov",
})


def _is_residue(path: str) -> bool:
    """True iff ``path`` is tool residue never worth an out-of-scope defect."""
    parts = path.split("/")
    if any(seg in _RESIDUE_SEGMENTS for seg in parts):
        return True
    if any(seg.endswith(".egg-info") for seg in parts):
        return True
    name = parts[-1]
    return name.endswith((".pyc", ".pyo")) or name.startswith(".coverage")


def _normalize_scopes(scope_paths) -> list[str] | None:
    """Scope specs normalized, or ``None`` when they mean the WHOLE tree.

    Whole-tree spellings are ``.``, ``""`` and ``./`` (after stripping leading
    ``./`` segments and trailing ``/``); for them nothing can be out of scope.
    Do NOT reuse ``reqcoverage._under_scope``: it matches NOTHING under
    ``["."]`` / ``["./src"]`` (verified), so it would flag every file under the
    documented headless default. An empty result is NOT whole-tree — no
    legitimate scope is empty, so empty fails closed (every path fires).
    """
    scopes: list[str] = []
    for raw in scope_paths or []:
        s = raw if isinstance(raw, str) else ""
        while s.startswith("./"):
            s = s[2:]
        s = s.rstrip("/")
        if s in ("", "."):
            return None
        scopes.append(s)
    return scopes


def out_of_scope_defects(full_paths, scope_paths) -> list[dict]:
    """One blocking HIGH CORRECTNESS defect per file changed OUTSIDE ``scope_paths``.

    The reviewed tree must equal the executed tree (S3(a)/R3): the scope-
    restricted ``diff.patch`` feeds every lens, but the coder's real blast radius
    is ``review_root`` — a change outside ``scope_paths`` (including deleting the
    very test that would catch the bug) was invisible to all six lenses while
    ``runcheck`` still ran the whole tree. ``full_paths`` is the machine-derived
    whole-tree change list (``difftool.change_paths`` — never parsed patch TEXT,
    which is content-spoofable and misses pure renames).

    HIGH rather than CRITICAL, deliberately: the legitimate case exists (a
    cross-cutting edit to a shared ``conftest.py``), and HIGH already blocks AND
    fires V7. This id is deliberately NOT in ``ORCHESTRATOR_DEFECT_IDS``: the
    in-loop resolution is the coder's (revert the out-of-scope part), so REFINE
    correctly hands the ``fix`` to the coder; the ``fix`` also names the other
    resolution — the HUMAN resolving it OUTSIDE the run — because ``scope_paths``
    is frozen and a legitimate edit correctly ends UNVERIFIED with the defect
    visible, never silently cleared.

    **A3 (2026-09-12), superseding the sentence this paragraph used to carry.** It
    said *"the HUMAN widening scope at the OUTPUT gate"*. There is no such door:
    ``scope_paths`` has exactly ONE writer in the whole system —
    ``ctxstore.init_run`` — and the OUTPUT gate offers Apply / Discard, never a
    scope edit. The remedy named a mutation no code performs, at a gate that does
    not offer it. The true and performable destination is stated instead: the human
    **accepts ⚠️ UNVERIFIED with the defect on the record, or cancels, resolves it
    outside the run, and re-invokes.** No command is prescribed — the h2a ledger
    measured that prescribing ``git stash push -u`` is inert in two states and
    destructive in three. The old sentence is superseded in place, not deleted:
    this repo records folds, it does not absorb them. Wired ONLY when
    ``difftool.git_tree_has_baseline`` holds (fold T2-F2): on a non-git tree or
    an unresolvable baseline this fold contributes ``[]``, because a non-git
    capture renders every pre-existing file as new.

    ADJUDICATED honest-false-positive, named for the CHANGELOG: git cannot
    timestamp untracked files, so a file that is UNTRACKED AT BASELINE and
    outside ``scope_paths`` fires even though nobody changed it this run
    (whole-branch review, Important-2). That is the correct terminal state,
    not a defect: an unreviewed file inside the executed tree (a root
    ``conftest.py`` pytest auto-loads is the canonical shape) is precisely the
    S3 class, and the human resolves it outside the run — accept ⚠️ UNVERIFIED
    with the defect recorded, or cancel, deal with the file, and re-invoke. (A3:
    this used to read *"widen scope or remove the file deliberately"*; widening
    scope is not a thing any code can do — see the supersession above.) The ``fix`` therefore forbids deleting a pre-existing file:
    the in-loop hazard was a coder "reverting" a user's scratch file to go
    green. A snapshot-at-INIT exclusion was rejected: the snapshot would be
    gate input living in the same writable ``.atlas/`` (the T4-F8 class).

    **H2 (v1.5.2.1) — the ``fix`` may never order a revert of a file the coder
    did not write.** v1.5.2 opened with *"if you made that change, revert it"*
    and keyed its escape clause on *"untracked at baseline"* — a git state, not
    authorship. On an ordinary interactive run (``review_root="."``) the user's
    own pre-existing work fires this lens, and the TRACKED-and-dirty case
    (``docs/notes.md``) missed that clause entirely, so a coder writing the
    user's REAL tree was told to revert it. The template is now keyed on the one
    fact the coder actually holds — did *I* create or modify this file during
    this task — and every other path falls through to an unconditional
    do-not-touch. **This is an INTERIM.** ``out_of_scope_defects`` takes paths
    and scopes only; provenance is not machine-determinable here (``baseline_sha``
    does not capture a dirty worktree, and "untracked ⇒ human" is the very
    heuristic that produced this defect), so the partition is stated to the coder
    as prose and MUST NOT be approximated in code. Three HIGH defects still emit
    on an honest dirty tree and the run still ends UNVERIFIED; the content-hashed
    pre-coder snapshot that actually fixes that is a v1.5.3 item. What this
    change buys is bounded and exact: the user's files are no longer at risk.

    **H1 (v1.5.2.1): the path is TARGET-CONTROLLED and this ``fix`` is a TRUSTED
    coder instruction**, so every place it appears — ``id``, ``location`` and
    ``fix`` — is rendered with ``json.dumps``. A filename may hold anything but
    NUL and ``/``, git tracks it, and the target's own build can create it during
    VERIFIED: measured, a newline-bearing name reached
    ``safewrap.coder_redispatch_packet`` byte-raw as a ``fix_instructions`` entry
    for a ``Write``/``Edit``-capable coder, with no critic subverted.
    ``json.dumps`` and NOT ``safewrap._sanitize_source`` (challenge fold F9): the
    sanitizer leaves TAB/ESC/VT/FF/BS intact, mutilates a legal ``a>>>b.py`` into
    ``ab.py``, and COLLIDES ``a\\nb.py`` with ``a b.py`` onto one id — three
    separate ways to lose or misattribute a defect. ``json.dumps`` is
    control-character-free, injective (two paths can never share an id),
    reversible with ``json.loads``, leaves ``>>>`` intact, and escapes the
    bidi-override characters that would otherwise visually reorder the coder's
    instruction. It is already this program's discipline for text crossing a
    machine-read boundary (``skills/atlas/SKILL.md:738``). The normalized scopes
    are rendered the same way and for the same reason: they come from the frozen
    packet, which is built from the raw user request.

    **Scope of the "trusted ⟺ zero target-derived bytes" criterion (fold F8):**
    after this change it holds for *floorsynth's own* coder-facing ids, and only
    those. It is FALSE today for three other trusted (non-orchestrator) ids that
    also reach ``fix_instructions`` byte-raw: ``pathcheck``'s ``P*`` (the cited
    path), ``sast``'s ``rules.*`` (semgrep's message verbatim) and ``astlens``'s
    ``AST*``. Moving those into ``ORCHESTRATOR_DEFECT_IDS`` is explicitly
    FORBIDDEN here — it would delete the coder's only in-loop resolution for
    genuine CRITICAL findings and manufacture an UNRESOLVABLE red. Their remedy
    is a v1.5.3 design item, not a hotfix.
    """
    scopes = _normalize_scopes(scope_paths)
    if scopes is None:
        return []
    out: list[dict] = []
    for path in sorted(set(full_paths or [])):
        if not isinstance(path, str) or not path:
            continue
        if _is_residue(path):
            continue
        if any(path == s or path.startswith(s + "/") for s in scopes):
            continue
        # H1: the path is target-controlled and every field below is read by the
        # coder as a trusted instruction, so it is quoted, not interpolated raw.
        safe_path = json.dumps(path)
        safe_scopes = ", ".join(json.dumps(s) for s in scopes) if scopes else "<none>"
        out.append({
            "id": "out-of-scope:%s" % safe_path,
            "category": "CORRECTNESS",
            "severity": "HIGH",
            "location": safe_path,
            # H2: the revert branch is keyed on the CODER's own authorship during
            # this task; every other file falls through to an unconditional
            # do-not-touch. Never re-narrow the default to a git state.
            "fix": "the change to %s is outside the frozen scope_paths (%s); if YOU "
                   "created or modified that file during this task, revert your own "
                   "change; otherwise it pre-existed this run — LEAVE IT ENTIRELY "
                   "UNTOUCHED, and never touch a file you did not author; this "
                   "defect is NOT yours to clear and NOT yours to work around — the "
                   "human resolves it outside this run, by accepting the UNVERIFIED "
                   "result with this defect on the record or by cancelling and "
                   "re-invoking; do not edit scope_paths"
                   % (safe_path, safe_scopes),
        })
    return out


def dimension_dissent_defects(raw_critics) -> list[dict]:
    """One blocking HIGH per critic whose judgment never reached ``defects[]``.

    S4/R4: ``verdict.merge`` recomputes ``verdict`` from ``defects[]`` and
    DISCARDS the critic's own ``verdict`` field; ``dimensions`` was written and
    read by nothing that decides anything. A critic that objects in prose
    (``dimensions[d] == "no"`` or ``verdict == "FAIL"``) without filing a
    corresponding blocking defect was silently read as a clean lens — verified
    end-to-end: all six dimensions ``"no"`` with empty defects printed
    ``✅ VERIFIED``. "Corresponding" means SAME critic, SAME dimension,
    severity in BLOCKING: a same-critic HIGH in the dissented dimension
    suppresses synthesis (the merge already blocks); a MEDIUM, or a blocking
    defect in another dimension, does not.

    Input shape: ``{artifact_name: critic_dict}`` for the artifacts that loaded
    (the SKILL's ``loaded_map``). HIGH rather than CRITICAL, deliberately:
    CRITICAL is this project's idiom for hard deterministic failures, and a
    synthesized proxy for unarticulated judgment would overstate confidence —
    HIGH already blocks. One defect per critic, category = the FIRST dissented
    dimension in rubric order (cross-lens dissent keeps the dissented dimension,
    fail-closed). Orchestrator-facing: the fix re-
    dispatches the critic, so the ids live in ``ORCHESTRATOR_DEFECT_IDS``.

    **These ids do NOT fire V7**, and an earlier revision of this docstring
    wrongly said a CORRECTNESS/SECURITY-category dissent "also fires V7". The
    REFINE? block (``skills/atlas/SKILL.md``) drops every
    ``ORCHESTRATOR_DEFECT_IDS`` member *before* evaluating both ``should_refine``
    and the V7 clause, so a HIGH ``dimension-dissent:correctness`` yields
    ``should_refine=False`` and ``v7=False`` — correctly, since the coder cannot
    articulate another agent's judgment and would burn a pass to no effect. The
    blocking is not lost: ``verdict.gate`` / ``final_status`` read the FULL
    merged critic, so the HIGH still ends the run ``⚠️ UNVERIFIED``, and the
    dissent has its own pre-REFINE remediation (one critic re-dispatch).
    Malformed entries are skipped — the schema floor (Step 3.4) and
    ``critics_missing_defects`` own those shapes.
    """
    blocking = _BLOCKING_SEV
    out: list[dict] = []
    for name, dimension in CRITIC_ARTIFACTS:
        critic = (raw_critics or {}).get(name)
        if not isinstance(critic, dict):
            continue
        dims = critic.get("dimensions")
        dims = dims if isinstance(dims, dict) else {}
        defects = critic.get("defects")
        defects = defects if isinstance(defects, list) else []

        def _corresponds(dim: str) -> bool:
            return any(
                isinstance(d, dict) and d.get("category") == dim
                and d.get("severity") in blocking
                for d in defects
            )

        dissented = [d for d in _DIMENSIONS
                     if dims.get(d) == "no" and not _corresponds(d)]
        has_blocking = any(
            isinstance(d, dict) and d.get("severity") in blocking for d in defects
        )
        if critic.get("verdict") == "FAIL" and not has_blocking:
            dissented = dissented or [dimension]
        if not dissented:
            continue
        out.append({
            "id": "dimension-dissent:%s" % dimension.lower(),
            "category": dissented[0],
            "severity": "HIGH",
            "location": ".atlas/<run_id>/%s" % name,
            "fix": "ORCHESTRATOR ACTION — not a coder task: re-dispatch the %s critic "
                   "once: articulate the dissent (%s) as a blocking defect with "
                   "evidence, or change the dimension verdict to yes — a dissent "
                   "without a blocking defect must never merge as a clean lens"
                   % (dimension, ", ".join(dissented)),
        })
    return out


def critics_stale_defects(loaded_map, current_pass: int) -> list[dict]:
    """One blocking CRITICAL per critic artifact whose currency stamp is wrong.

    S5: critic artifact names are pass-invariant and REFINE re-enters
    CODED→VERIFIED in the same run dir, so existence was never freshness —
    a pass-1 CLEAN artifact read as a fresh lens on code that critic never
    saw (verified end-to-end at v1.5.1). Each artifact is stamped at write
    time with ``pass = ctxstore.get_refine_passes(...)`` (orchestrator
    metadata added AFTER ``enforce_critic_schema`` passes — CF-0 — never part
    of the validated object), and the stamp must equal the current pass.

    Back-compat: an artifact with NO ``pass`` field is stale — EXCEPT at
    ``current_pass == 0``, where it can only be from this run's first VERIFIED
    (a v1.5.1 artifact carried through an upgrade-resume, fold T4-F4). The
    check lives ONLY in the Step 4+5 fold, never at OUTPUT. Asymmetric by
    design: a stale RED artifact keeps the run red through its own defects;
    this floor exists for the stale CLEAN one. Orchestrator-facing: the fix
    re-dispatches the critic, never the coder.
    """
    out: list[dict] = []
    for name, dimension in CRITIC_ARTIFACTS:
        critic = (loaded_map or {}).get(name)
        if not isinstance(critic, dict):
            continue
        stamp = critic.get("pass", ...)
        fresh = (stamp == current_pass) if stamp is not ... else (current_pass == 0)
        if fresh:
            continue
        out.append({
            "id": "critic-stale:%s" % dimension.lower(),
            "category": dimension,
            "severity": "CRITICAL",
            "location": ".atlas/<run_id>/%s" % name,
            "fix": "ORCHESTRATOR ACTION — not a coder task: re-dispatch the %s critic "
                   "and persist its JSON for the current refine pass (%s); a lens "
                   "stamped for an earlier pass never reviewed this tree"
                   % (dimension, current_pass),
        })
    return out


# One reason string per INDEPENDENT ledger-shape failure ``stale_verdict_defects``
# detects. They are separate constants, and the emitted ``fix`` names ONLY the
# reasons that actually fired, because the four shapes have genuinely different
# diagnoses and genuinely different remedies (fold M-1). Handing an honest
# ROLLBACK-after-REFINE or a coder-timeout run "the tree may have mutated after
# verification" would be a fabricated accusation about work nobody did: neither
# shape mutates anything, and a wrong diagnosis on a correct RED is how an
# orchestrator gets talked into "fixing" the wrong thing.
_STALE_REASON_ORDERING = (
    "a CODED record post-dates the last VERIFIED, so the tree may have mutated "
    "after verification — re-run CODED → VERIFIED"
)
_STALE_REASON_ADJACENCY = (
    "the ledger contains a stage pair that is not a legal transition of this "
    "machine, so the recorded trajectory is not a path the run can have taken — "
    "identify the transition that was skipped or mis-recorded and report it"
)
_STALE_REASON_REFINE_UNRESOLVED = (
    "a REFINE record post-dates the last CODED, so the refine pass the gate "
    "forced never re-entered CODED and NO verification covers the tree as it now "
    "stands — re-enter CODED and re-run VERIFIED; if the coder could not be "
    "re-run at all (timeout, budget spent), this is the degraded could-not-verify "
    "path and the run must end ⚠️ UNVERIFIED with budget_exhausted = True"
)
_STALE_REASON_MISSING = (
    "the ledger has no record of the mandatory stage(s) %s, so the run never "
    "recorded passing through them and its verdict does not cover the machine it "
    "claims — report the skipped stage(s); the run ends ⚠️ UNVERIFIED"
)
#: Every reason above is ``<diagnosis> — <remedy>``; ``diagnose=True`` returns the diagnosis
#: half only, for a reader (the Claude Stop hook) that judges a FINISHED run, where an in-loop
#: remedy ("re-run CODED → VERIFIED") would be an instruction to rewind it.
_REASON_SPLIT = " — "
#: The shared tail of the emitted ``fix``. The tail itself names no repair (a record written to
#: fill a gap is exactly what condition (b) exists to catch); the ordering and refine reasons
#: keep their in-loop remedies for the in-loop reader (``scripts/verification_harness.py``).
_STALE_FIX_TAIL = (". Recompute the verdict with this defect folded in before printing any "
                   "status, and never back-fill a stage record with advance().")


def _distinct_verified(a: dict, b: dict) -> bool:
    """True iff ``a`` and ``b`` are VERIFIED records of two different reviewed diffs."""
    da, db = a.get("diff_sha256"), b.get("diff_sha256")
    return (a.get("stage") == b.get("stage") == "VERIFIED"
            and isinstance(da, str) and isinstance(db, str) and da != db)


def _normalized_stages(records: list[dict]) -> list[str]:
    """The stage sequence :func:`stale_verdict_defects` judges (PURE).

    ``ROLLBACK`` records are dropped and an adjacent repeat collapses, EXCEPT two VERIFIED
    records that are adjacent in the RAW log and name different reviewed diffs
    (``diff_sha256``): that is a pass whose REFINE and CODED were skipped (B10), kept as a
    ``VERIFIED -> VERIFIED`` pair. A ROLLBACK between them separates them -- the
    re-verification of a restored tree is honest -- and a missing or ``None`` identity
    (legacy records) never counts as distinct.
    """
    out: list[str] = []
    prev = None
    rolled_back = False
    for r in records:
        stage = r.get("stage")
        if not isinstance(stage, str):
            continue
        if stage == "ROLLBACK":
            rolled_back = True
            continue
        keep = (prev is None or stage != prev.get("stage")
                or (not rolled_back and _distinct_verified(prev, r)))
        if keep:
            out.append(stage)
        prev, rolled_back = r, False
    return out


def stale_verdict_defects(log_records, diagnose: bool = False) -> list[dict] | list[tuple[str, str]]:
    """One blocking DOES-IT-RUN/CRITICAL when the ledger's stage SHAPE is broken.

    S10: ``ctxstore.advance`` is a permissive recorder and
    ``verdict.missing_stages`` is set-membership — order-blind — so a ledger
    reading ``[..., VERIFIED, REFINE, CODED, OUTPUT]`` (the tree mutated AFTER
    verification) printed a stale ✅. FOUR conditions, any one sufficient:
    (a) the last CODED record's APPEND-ORDER index exceeds the last
    VERIFIED record's; (b) any adjacent pair fails ``fsm.legal_transition``;
    (c) the last REFINE record's index exceeds the last CODED record's;
    (d) a mandatory stage other than OUTPUT has no record at all. (d) closes the
    B10 Codex false green on candidate 1521e71: a root that skipped INIT and
    INTENT_CAPTURED left a ledger whose every remaining pair is legal, and
    ``verdict.missing_stages`` at OUTPUT is a reporting rung, never a gate.
    Append-order index, NEVER a timestamp — the ledger clock is
    second-granular, so a fast honest run shares one ``ts`` across entries
    (fold T4-F2).

    (c) is H6 (v1.5.2.1), and it is deliberately a TRAILING-SHAPE test rather
    than the pairwise "the record after a REFINE is not CODED" it is tempting to
    write. This function is called by ``skills/atlas/SKILL.md``'s OUTPUT block
    **36 lines before** that block's own ``advance(..., "OUTPUT")``, so at the
    real evaluation point a run that crashed after ``advance(REFINE)`` presents a
    ledger ENDING at ``REFINE``, with no successor record at all — a pairwise
    condition has no pair to look at and can never fire, while an
    OUTPUT-terminated test fixture makes it look closed. The honest crash then
    resumed at OUTPUT (``STAGES`` order puts OUTPUT after REFINE), the forced
    refine never ran, and the run printed ✅ off a verdict the gate had already
    superseded. Corollary for anyone adding a fixture here: **truncate it where
    the SKILL evaluates it**, and never append an ``OUTPUT`` record unless the
    fixture also models the ``cancelled=True`` early return below.

    The sequence is normalized FIRST (fold T4-F1), because honest sequences
    contain shapes that are not machine transitions: ``stage == "ROLLBACK"``
    records are dropped (they are ledger markers, not transitions), adjacent
    duplicates are collapsed (``advance`` appends the log line before writing
    state.json, so a crash-resume re-records one stage — idempotent, benign) —
    with ONE exception (B10, :func:`_normalized_stages`): two VERIFIED records
    adjacent in the RAW log that name different reviewed diffs (``diff_sha256``)
    are a pass whose REFINE and CODED were skipped and are kept as a
    ``VERIFIED -> VERIFIED`` pair for the adjacency condition; a ROLLBACK record
    between them separates them (re-verifying a restored tree is honest), and a
    missing or ``None`` identity never counts as distinct —
    and a ledger whose final OUTPUT record carries ``cancelled=True`` is
    skipped outright. **That marker now has TWO producers, not one.** It began
    as the sanctioned pre-CODE cancel; the E-1 unresolvable-baseline abort
    (``skills/atlas/SKILL.md`` VERIFIED Step 1) is the second, and it fires
    AFTER ``CODED``, so a legitimate ledger may now read
    ``[..., CODED, OUTPUT{cancelled}]`` or ``[..., REFINE, CODED, OUTPUT{cancelled}]``.
    Both round-3 judges flagged that this docstring described only the first.
    The early return is deliberately blanket for both: on either route no
    verification ran, so there is no stage order to police and no verdict to be
    stale against — and neither route can reach a green, because each ends at
    the UNVERIFIED terminal. The S10 attack shape has no duplicates and still
    trips (a) and (b) after normalization.

    At most ONE defect is ever returned: the four conditions share one id, one
    location and one remedy sentence, and differ only in the reason text, which
    names exactly the conditions that fired. A ledger tripping two of them is one
    broken ledger, not two defects — and keeping the arity at one is what lets
    every ``len(...) == 1`` pin in the matrix stay a pin.

    ``diagnose=True`` returns ``[(condition, diagnosis)]`` instead — condition one of
    ``ordering`` / ``adjacency`` / ``refine`` / ``missing``, diagnosis the reason's text before
    its remedy — from the SAME branches, so a reader cannot drift from what fires.

    NON-RAISING, deliberately: it records a defect; it does not turn
    ``advance`` into a hard error — resume-after-compaction legitimately
    re-enters stages and must keep working. Scoped to the single-change atlas
    machine: the weave root ledger uses outer stages (DECOMPOSED…) that are
    not fsm edges at all.
    """
    from scripts import fsm

    records = [r for r in (log_records or []) if isinstance(r, dict)]
    if records:
        last = records[-1]
        if last.get("stage") == "OUTPUT" and last.get("cancelled"):
            return []
    deduped = _normalized_stages(records)

    last_coded = max((i for i, s in enumerate(deduped) if s == "CODED"), default=-1)
    last_verified = max((i for i, s in enumerate(deduped) if s == "VERIFIED"), default=-1)
    last_refine = max((i for i, s in enumerate(deduped) if s == "REFINE"), default=-1)
    reasons: list[tuple[str, str]] = []
    if last_coded >= 0 and last_verified >= 0 and last_coded > last_verified:
        reasons.append(("ordering", _STALE_REASON_ORDERING))
    if any(not fsm.legal_transition(a, b) for a, b in zip(deduped, deduped[1:])):
        reasons.append(("adjacency", _STALE_REASON_ADJACENCY))
    # No ``last_refine >= 0`` guard is needed or wanted: the absent-REFINE
    # sentinel is -1 and ``last_coded`` is never below -1, so an empty or
    # pre-CODED ledger cannot satisfy this. A redundant conjunct here would be a
    # branch no mutation could kill.
    if last_refine > last_coded:
        reasons.append(("refine", _STALE_REASON_REFINE_UNRESOLVED))
    # (d) B10 Codex, candidate 1521e71: a root that skipped INIT/INTENT_CAPTURED left
    # a ledger whose every adjacent pair is legal, so (a)-(c) were silent and the run
    # printed a green. OUTPUT is excluded: the SKILL folds BEFORE advance(OUTPUT).
    missing = [s for s in verdict.MANDATORY_STAGES if s != "OUTPUT" and s not in deduped]
    if missing:
        reasons.append(("missing", _STALE_REASON_MISSING % ", ".join(missing)))
    if diagnose:
        return [(k, r.split(_REASON_SPLIT, 1)[0]) for k, r in reasons]
    if not reasons:
        return []
    return [{
        "id": "stale-verdict",
        "category": "DOES-IT-RUN",
        "severity": "CRITICAL",
        "location": ".atlas/<run_id>/log.jsonl",
        "fix": "ORCHESTRATOR ACTION — not a coder task: " + "; also ".join(r for _, r in reasons)
               + _STALE_FIX_TAIL,
    }]


# V7 rule (rubric.md, "Severity-trust caveat (V7)"): these categories force a pass at ANY severity.
_V7_CATEGORIES: tuple[str, ...] = ("CORRECTNESS", "SECURITY")
_REFINE_REASON_BASE = (
    "a coder-actionable CRITICAL/HIGH defect remained with %d refine pass(es) recorded, "
    "under the MAX_PASSES=%d cap"
)
_REFINE_REASON_V7 = (
    "a coder-actionable CORRECTNESS/SECURITY defect remained with %d refine pass(es) "
    "recorded, and V7 forces one pass at any severity"
)


#: The Stop hook's diagnosis per fired clause (``diagnose=True``): what happened, no remedy.
_REFINE_SKIPPED_DIAGNOSIS = ("the REFINE? rule required a refine pass after the last VERIFIED "
                             "and the ledger records none (%s)")


def _refine_reasons(merged, passes: int) -> list[str]:
    """Which REFINE? clauses fire for ``merged`` at ``passes`` (``"base"``, ``"v7"``)."""
    actionable = {"defects": [d for d in (merged or {}).get("defects", []) or []
                              if isinstance(d, dict)
                              and d.get("id") not in ORCHESTRATOR_DEFECT_IDS]}
    reasons: list[str] = []
    if verdict.should_refine(actionable, passes):
        reasons.append("base")
    if passes < 1 and any(d.get("category") in _V7_CATEGORIES for d in actionable["defects"]):
        reasons.append("v7")
    return reasons


def refine_required(merged, passes: int) -> bool:
    """THE REFINE? decision (SKILL ``### REFINE?``) — the one place the rule is written.

    The base rule is ``verdict.should_refine`` (a CRITICAL/HIGH defect and
    ``passes < MAX_PASSES``); layered on top is V7 — any CORRECTNESS/SECURITY
    defect at ANY severity forces one pass, guarded by ``passes < 1`` so the loop
    still halts at ``MAX_PASSES``. Both read only coder-actionable defects: ids in
    ``ORCHESTRATOR_DEFECT_IDS`` have their own remediation paths and never burn a
    coder pass. ``passes`` MUST be the ledger count (``ctxstore.get_refine_passes``).

    It lived inline in the REFINE? heredoc until B10 measured roots that never ran
    that heredoc and typed their own ``{"refine": false}``. The heredoc now calls
    this function, and :func:`refine_skipped_defects` calls it again at OUTPUT, so
    the decision the run was owed and the decision checked afterwards cannot drift.
    Pure; emits nothing.
    """
    return bool(_refine_reasons(merged, passes))


def refine_skipped_defects(merged, log_records, diagnose: bool = False) -> list[dict] | list[tuple[str, str]]:
    """One blocking CRITICAL when the ledger shows a refine pass the rule required was skipped.

    B10 (Codex run r-20261112T111554Z-28ebd8ea945e, and Claude Code roots on the
    failing fixture): the root skipped the REFINE? block and went VERIFIED →
    OUTPUT with ``should_refine`` True. With a CRITICAL left, ``final_status``
    still said UNVERIFIED; but V7 fires on a LOW/MEDIUM CORRECTNESS/SECURITY
    defect, which ``final_status`` does not block on, so the same skip over such a
    defect printed ✅ with the rule enforced by prose alone.

    The SKILL's OUTPUT block calls this BEFORE ``final_status``, on the merged
    critic of the last VERIFIED and the append-only ledger. The decision that was
    due after that VERIFIED is re-taken exactly: ``passes`` is the number of
    ``REFINE`` records (the ``ctxstore.get_refine_passes`` count), and the rule is
    :func:`refine_required`. Silent, by construction, on every honest shape:

    - a REFINE record after the last VERIFIED means the pass WAS taken (and the
      re-verification is missing — the degraded ``budget_exhausted`` path and
      ``stale_verdict_defects`` (a)/(c) own that, so it is not accused of a skip);
    - no VERIFIED record means no decision was ever due;
    - a final ``OUTPUT{cancelled}`` record is a sanctioned exit, as in
      ``stale_verdict_defects``;
    - at ``MAX_PASSES`` passes, or with only orchestrator defects left, the rule
      itself says no.

    At most ONE defect; its ``fix`` names only the clause(s) that fired and
    interpolates no critic-authored text. Orchestrator-facing (the id is in
    ``ORCHESTRATOR_DEFECT_IDS``): the coder cannot take a pass the root skipped.

    ``diagnose=True`` returns ``[(clause, diagnosis)]`` instead — clause ``base`` or
    ``v7`` — from the SAME branches, with no remedy text, for the Claude Stop hook,
    which judges a FINISHED run (as ``stale_verdict_defects(..., diagnose=True)``). A
    trailing OUTPUT record does not hide a skip: only a REFINE after the last VERIFIED
    counts as the pass taken.
    """
    records = [r for r in (log_records or []) if isinstance(r, dict)]
    if records and records[-1].get("stage") == "OUTPUT" and records[-1].get("cancelled"):
        return []
    stages = [r.get("stage") for r in records]
    last_verified = max((i for i, s in enumerate(stages) if s == "VERIFIED"), default=-1)
    if last_verified < 0 or "REFINE" in stages[last_verified + 1:]:
        return []
    passes = stages.count("REFINE")
    reasons = _refine_reasons(merged, passes)
    if not reasons:
        return []
    text = []
    if "base" in reasons:
        text.append(("base", _REFINE_REASON_BASE % (passes, verdict.MAX_PASSES)))
    if "v7" in reasons:
        text.append(("v7", _REFINE_REASON_V7 % passes))
    if diagnose:
        return [(k, _REFINE_SKIPPED_DIAGNOSIS % why) for k, why in text]
    return [{
        "id": "refine-skipped",
        "category": "DOES-IT-RUN",
        "severity": "CRITICAL",
        "location": ".atlas/<run_id>/log.jsonl",
        "fix": "ORCHESTRATOR ACTION — not a coder task: the REFINE? decision "
               "(floorsynth.refine_required) required a refine pass after the last "
               "VERIFIED, and the ledger records none — " + "; also ".join(w for _, w in text)
               + ". The fixes that pass owed were never attempted, so the run ends "
               "⚠️ UNVERIFIED; never decide REFINE? by hand.",
    }]


def critics_missing_defects(loaded_artifacts) -> list[dict]:
    """One BLOCKING defect per judgment-critic artifact that failed to load.

    The pre-floorsynth Step 4+5 substituted ``{"dimensions": {}, "defects": [],
    "verdict": "OK"}`` on a read failure; today's block appends nothing and records
    which artifacts loaded. Either way ``verdict.merge``
    (``scripts/verdict.py:95-98``) SYNTHESISES all six dimensions as ``yes`` for a
    critic that is not there, and ``quality.enforce_critic_schema`` cannot see it,
    because it only ever validates the MERGED shape — so without this function an
    undispatched or lost critic is indistinguishable from a clean lens.

    The category is the MISSING LENS'S OWN dimension, never ``"SCHEMA"``:
    ``enforce_critic_schema`` (``scripts/quality.py:78-82``) rejects any category
    outside ``rubric.DIMENSIONS``, so a ``SCHEMA``-category defect added before
    validation would raise a schema error about this very defect.
    """
    present = set(loaded_artifacts or ())
    out: list[dict] = []
    for name, dimension in CRITIC_ARTIFACTS:
        if name in present:
            continue
        out.append({
            "id": "critic-missing:%s" % dimension.lower(),
            "category": dimension,
            "severity": "CRITICAL",
            "location": ".atlas/<run_id>/%s" % name,
            "fix": "ORCHESTRATOR ACTION — not a coder task: re-dispatch the %s critic and "
                   "persist its JSON; a lens that produced no judgment is never a clean "
                   "lens" % dimension,
        })
    return out


def merge_and_validate(critics: list[dict], script_defects: list[dict]) -> tuple[dict, list[str]]:
    """The two-phase merge → validate → re-merge cycle (SKILL Step 4+5).

    Load-bearing: without the re-merge, ``gate`` returns UNVERIFIED (its
    ``schema_errors`` condition) while ``merged_critic.json`` — the artifact OUTPUT
    and ``bench`` actually read — still says OK. The synthesised ``critic-schema``
    defect keeps category ``"SCHEMA"`` and is appended AFTER validation, exactly as
    the SKILL does, so it is never itself validated.
    """
    defects = list(script_defects or [])
    merged = verdict.merge(critics, defects)
    schema_errors = quality.enforce_critic_schema(merged)
    if schema_errors:
        defects.append({
            "id": "critic-schema",
            "category": "SCHEMA",
            "severity": "CRITICAL",
            "location": "merged_critic.json",
            "fix": "ORCHESTRATOR ACTION — not a coder task: critic JSON must satisfy "
                   "enforce_critic_schema",
        })
        merged = verdict.merge(critics, defects)
    return merged, schema_errors
