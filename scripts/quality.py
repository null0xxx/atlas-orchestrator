"""Deterministic quality layer for the 6-eye harness (ported from apex ``kimi_quality.py``).

Two responsibilities, both purely mechanical (no model judgment):

- ``enforce_critic_schema`` — hard-enforces the canonical critic shape from
  ``references/schemas.json`` / ``references/rubric.md``: top keys exactly
  ``{dimensions, defects, verdict}``; every ``dimensions`` value is the string
  "yes"/"no"; every defect names a canonical rubric dimension at a valid
  severity; and ``verdict`` is consistent with the presence of a CRITICAL/HIGH
  defect. Structural type-checking (``validate.py``) is too loose to catch an
  object-valued dimension or an inconsistent verdict, so this makes those a rule.
- ``lint_deliverable`` — the deterministic floor for lenses 2 (CODE-QUALITY)
  and 4 (TEST-ADEQUACY), and for **those two only**. It is **config-driven and
  language-agnostic**: the banned debug-token list and the test glob come from
  the task-packet ``config``, never hard-coded to any language. Every defect it
  emits is capped at **MEDIUM** — a text heuristic must never emit HIGH (V6).

  **It emits NO SECURITY defect, at any severity, for any input.** This module
  has never carried the "static grep for known secret/eval/unsafe-shell
  patterns" that ``references/rubric.md`` used to attribute to it; lens 3's only
  deterministic floor is ``scripts/sast.py`` (semgrep), which is fail-open, so
  on a semgrep-less run lens 3 has no deterministic floor at all. Anything that
  adds a SECURITY emitter here must update ``references/rubric.md``'s Lens 3
  section in the same change — ``tests/test_doc_fictions.py`` pins the pair.

The two defect producers above both return ``list[dict]`` defects in the ``{id,
category, severity, location, fix}`` shape used across the backbone, so the
orchestrator merges them into ``critic.defects`` identically.

Beside those two defect producers the module holds one guard, also purely mechanical,
over the RAW critic before persistence: ``critic_location_errors`` (#69 e1) -- a
critic may only locate a defect in a file this run changed. Shape validation alone let
a critic cite a file the change never touched (a fabricated location) and merge as a
clean lens. The Step-3.4 persist block calls it with ``changed_path_set`` -- the paths
of the captured ``diff.patch`` the critic was shown, plus the pre-build path list when
its baseline stamp matches (``difftool.pre_build_paths``, the one acceptance rule the
Step 4+5 fold applies to the same artifact) -- and rejects a failing critic on the same
``CRITIC_SCHEMA_ERRORS`` path as a schema error. It returns violation strings, not
defects, each naming only the rejected path (never the allowed set), and is never
applied to the defects the orchestrator synthesizes: those are added after Step 3.4
and never pass through it.
"""
from __future__ import annotations

import os

# Canonical rubric vocabulary — the 6 lenses, severity ladder, blocking subset
# and critic-schema key sets (references/rubric.md). Single-sourced in
# ``scripts.rubric`` (F6) so this core and ``verdict``/``run_negative_gate``
# cannot drift; every dimension key and every defect category is one of the
# ``_DIMENSIONS`` strings.
from scripts.rubric import (
    BLOCKING as _BLOCKING,
    CRITIC_TOP_KEYS as _CRITIC_TOP_KEYS,
    DEFECT_KEYS as _DEFECT_KEYS,
    DIMENSIONS as _DIMENSIONS,
    SEVERITIES as _SEVERITIES,
)
# The one path-claim rule (a "/" or a known extension), shared with the harness pathcheck.
from scripts.pathcheck import is_path_claim
# The pre-build path list's one acceptance rule, beside the producer of the list.
from scripts.difftool import pre_build_paths

# Heuristic defects are gameable both ways (V6), so they are capped here and can
# never flip the gate on their own.
_HEURISTIC_SEVERITY = "MEDIUM"


def enforce_critic_schema(
    critic: dict, *, reserved_ids: frozenset[str] = frozenset()
) -> list[str]:
    """Return schema-violation strings for ``critic``; empty means well-formed.

    Stricter than structural ``validate.py``: enforces the *value* shapes the
    rubric mandates (yes/no dimensions, canonical categories/severities,
    verdict-vs-defect consistency, no stray top-level keys), so the orchestrator
    can re-prompt a critic whose output drifts. Never raises on malformed input
    — a non-dict ``critic`` is itself a violation (S4: a valid-JSON non-object
    critic must reach the documented CRITIC_SCHEMA_ERRORS re-dispatch path, not
    crash the validate block with a bare AttributeError).

    Args:
        critic: the object to validate.
        reserved_ids: keyword-only. Defect ids a critic may not claim. Empty by
            default, so every pre-existing single-argument call site — including
            ``floorsynth.merge_and_validate`` and ``run_negative_gate`` — keeps
            validating the MERGED object, which legitimately carries the floor's
            own ids. Only the RAW-critic gate at ``skills/atlas/SKILL.md``
            Step 3.4 passes a set, and it passes exactly
            ``floorsynth.ORCHESTRATOR_DEFECT_IDS``.

    H4 (v1.5.2.1), with its rationale corrected by execution (challenge fold
    F7). The original claim — "a critic forging a floor id gets its ``fix``
    treated as plugin-authored" — is REFUTED: a critic's ``fix`` is *already* a
    trusted coder instruction by design (``skills/atlas/SKILL.md:906-915``), so
    ``{"id": "runcheck"}`` behaves byte-identically to an honest ``C1``
    (measured across five ids: ``forwarded=True should_refine=True
    final=UNVERIFIED``). The reachable hole is the REVERSE direction: an
    **orchestrator** id lets a critic **delete its own CRITICAL from the refine
    loop**, because those ids are fenced OUT of the coder re-dispatch — measured,
    ``id=stale-verdict`` gives ``forwarded=False should_refine=False v7=False``.

    So the reserved set is ``ORCHESTRATOR_DEFECT_IDS`` and nothing else.
    Reserving ``runcheck``/``docs-naming``/``empty-diff``/``out-of-scope:*``
    would MANUFACTURE A RED on an honest tree: no critic role file instructed
    any id format before this release, and the correctness critic is handed
    ``runcheck`` evidence *by name*, so a critic labelling that defect
    ``runcheck`` is a plausible honest emission — it would burn the one
    sanctioned re-dispatch and can land at ``critic-missing:<lens>`` on a green
    tree, for zero security gain. The reservation's safety instead rests on the
    id format now being INSTRUCTED, in all four ``agents/*-critic.md`` role
    files, alongside the list of ids a critic must never claim.
    """
    errs: list[str] = []

    if not isinstance(critic, dict):
        return ["critic: must be a JSON object, got %s" % type(critic).__name__]

    dims = critic.get("dimensions")
    if not isinstance(dims, dict):
        errs.append("dimensions: must be an object keyed by rubric dimension")
    else:
        for d in _DIMENSIONS:
            if d not in dims:
                errs.append(f"dimensions: missing dimension '{d}'")
            elif dims[d] not in ("yes", "no"):
                errs.append(
                    f"dimensions.{d}: must be the string 'yes' or 'no', "
                    f"got {type(dims[d]).__name__} ({dims[d]!r})"
                )
        stray_dims = sorted(set(dims) - set(_DIMENSIONS))
        if stray_dims:
            errs.append(
                "dimensions: unknown dimension keys (not rubric dimensions): "
                f"{stray_dims}"
            )

    defects = critic.get("defects")
    if not isinstance(defects, list):
        errs.append("defects: must be a list")
        defects = []
    for i, df in enumerate(defects):
        if not isinstance(df, dict):
            errs.append(f"defects[{i}]: must be an object")
            continue
        missing = _DEFECT_KEYS - df.keys()
        if missing:
            errs.append(f"defects[{i}]: missing keys {sorted(missing)}")
        if df.get("severity") not in _SEVERITIES:
            errs.append(f"defects[{i}].severity: must be one of {sorted(_SEVERITIES)}")
        if df.get("category") not in _DIMENSIONS:
            errs.append(
                f"defects[{i}].category: must be a rubric dimension "
                f"(one of {list(_DIMENSIONS)})"
            )
        # isinstance first: a non-string ``id`` (a list, an object) is unhashable
        # and ``x in frozenset`` would raise — this function must NEVER raise on
        # malformed input, or a valid-JSON garbage critic crashes the validate
        # block instead of reaching CRITIC_SCHEMA_ERRORS (S4).
        if reserved_ids and isinstance(df.get("id"), str) and df["id"] in reserved_ids:
            errs.append(
                f"defects[{i}].id: {df.get('id')!r} is reserved for defects the "
                f"orchestrator synthesizes itself and must not be claimed by a "
                f"critic (a reserved id is fenced out of the coder re-dispatch, "
                f"so claiming one would delete this defect from the refine "
                f"loop); use your own lens-local id (C1/Q1/S1, ...)"
            )

    verdict = critic.get("verdict")
    if verdict not in ("OK", "FAIL"):
        errs.append("verdict: must be 'OK' or 'FAIL'")
    else:
        has_blocking = any(
            isinstance(df, dict) and df.get("severity") in _BLOCKING for df in defects
        )
        expected = "FAIL" if has_blocking else "OK"
        if verdict != expected:
            errs.append(
                f"verdict: inconsistent — is '{verdict}' but with "
                f"{'a' if has_blocking else 'no'} CRITICAL/HIGH defect it must be '{expected}'"
            )

    if "axis" in critic:
        axis = critic.get("axis")
        if not isinstance(axis, str) or axis.strip().lower() not in ("spec", "standards"):
            errs.append("axis: must be 'spec' or 'standards'")

    stray = set(critic.keys()) - _CRITIC_TOP_KEYS
    if stray:
        errs.append(f"unexpected top-level keys (not in critic schema): {sorted(stray)}")

    return errs


#: Characters stripped from either end of a location token before it is judged.
_LEAD_PUNCT = "`'\"([{<*"
_TRAIL_PUNCT = "`'\")]}>,;:.*"
#: The prefixes git puts on a diff header path (the old and the new side), dropped only
#: when what remains is a changed path.
_GIT_PREFIXES = ("a/", "b/")
#: Longest location excerpt quoted back in an error line.
_EXCERPT = 80
#: How ``reqcoverage`` locates its floor defects: ``success_criteria[<i>]`` (#69 de C1).
_CRITERION_REF = "success_criteria["
#: Where a location token may end before its line or its next file (``x.py(42)``, ``a.py,b.py``).
_TOKEN_CUTS = ":#(,"


def changed_paths_from(diff, full_paths_artifact, baseline: str) -> set[str] | None:
    """The run's changed-path set (pure): ``None`` when it cannot be established.

    Every path a header of the captured ``diff`` names (``integrate.touched_files``: the
    ``+++``/``---`` headers outside hunks and rename/copy endpoints, ``a/``/``b/`` and
    ``/dev/null`` dropped), plus the string entries of the pre-build path list when
    ``difftool.pre_build_paths`` -- the one acceptance rule, beside the producer of the
    list -- honours it. A ``diff`` that is not a string, or a set that comes out empty,
    is None: the location check is then skipped, never run against an empty set that
    would reject every defect.
    """
    from scripts.integrate import touched_files   # deferred: integrate imports verdict
    if not isinstance(diff, str):
        return None
    paths = {_norm_path(p) for p in touched_files(diff)}
    pre = pre_build_paths(full_paths_artifact, baseline)
    paths.update(_norm_path(p) for p in pre or () if isinstance(p, str))
    paths.discard("")
    return paths or None


def changed_path_set(base: str, run: str) -> set[str] | None:
    """The changed-path set of run ``run`` under ``base`` (the I/O hand of :func:`changed_paths_from`).

    Reads the captured ``diff.patch``, then the pre-build path list and the run's
    ``baseline_sha`` through ``ctxstore``. An unreadable diff is None (skip the check);
    an absent or unreadable list or state only drops the pre-build list, whose stamp then
    cannot be checked. Never raises on unreadable input.
    """
    from scripts import ctxstore
    try:
        diff = ctxstore.read_artifact(base, run, "diff.patch")
    except (OSError, ValueError):
        return None
    try:
        baseline = (ctxstore.get_state(base, run).get("baseline_sha") or "").strip()
        pre = ctxstore.read_artifact(base, run, "full_paths.json")
    except (OSError, ValueError, AttributeError):
        baseline, pre = "", None
    return changed_paths_from(diff, pre, baseline)


def _norm_path(path: str) -> str:
    while path.startswith("./"):
        path = path[2:]
    return path


def _relative(text: str, root: str | None) -> str:
    """``text`` with its leading punctuation stripped, made relative to ``root``, ``./`` dropped."""
    text = text.lstrip(_LEAD_PUNCT)
    if root and text.startswith(root + "/"):
        text = text[len(root) + 1:]
    return _norm_path(text)


def _opens_with_changed(location: str, changed: set[str], root: str | None) -> bool:
    """Whether ``location`` OPENS with a changed path, read before any tokenising (pure).

    The normalised start of the location (:func:`_relative`, also with a git ``a/``/``b/``
    prefix dropped) must be a changed path followed by the end, ``:``, ``#``, ``(``, ``,``
    or whitespace, optionally after a closing backtick, quote or bracket -- so a path
    holding a space (``src/run tool.py:30``), a call-style line (``x.py(42)``) and a file
    list (``a.py,b.py``) reach their file, while ``Makefile.bak`` is not ``Makefile``.
    """
    head = _relative(location.lstrip(), root)
    heads = [head] + [head[2:] for pre in _GIT_PREFIXES if head.startswith(pre)]
    for h in heads:
        for path in changed:
            if not (path and h.startswith(path)):
                continue
            rest = h[len(path):]
            after = rest.lstrip(_TRAIL_PUNCT)
            stripped = rest[:len(rest) - len(after)]   # the trailing punctuation run
            # The path ends where the location's token does when nothing follows, when
            # whitespace follows, or when a `_TOKEN_CUTS` character follows or sits in the
            # stripped punctuation -- an anchor `#` or a call-style `(line)` follows the
            # path, while `Makefile:42` puts the `:` before the line number and
            # `a.py,b.py` names a second file -- so a mere suffix (`Makefile.bak`, `x.pyc`)
            # never reads as the changed path.
            if (not after or after[0].isspace() or after[0] in _TOKEN_CUTS
                    or any(c in stripped for c in _TOKEN_CUTS)):
                return True
    return False


def _location_forms(raw: str, root: str | None) -> list[str]:
    """The forms one location token may name a file by, most specific first (pure).

    Surrounding backticks, quotes, brackets and trailing punctuation are stripped, an
    absolute path under ``root`` is made relative, and a leading ``./`` is dropped; then
    the token is offered cut at the first of ``:``, ``#``, ``(`` and ``,``, at its first
    ``:`` and ``#`` together, at each of those alone, and whole -- so ``Makefile:42``,
    ``x.py:42,57``, ``x.py:L42``, ``x.py:func``, ``tests/test_x.py::TestA::test_b``,
    ``x.py#L4``, ``x.py(42)`` and ``a.py,b.py`` all reach their file.
    """
    token = _relative(raw.rstrip(_TRAIL_PUNCT), root)
    colon, hash_ = token.split(":", 1)[0], token.split("#", 1)[0]
    first = token
    for cut in _TOKEN_CUTS:   # the prefix before the earliest of them
        first = first.split(cut, 1)[0]
    forms = [f.rstrip(_TRAIL_PUNCT) for f in (first, colon.split("#", 1)[0], colon, hash_, token)]
    return [f for i, f in enumerate(forms) if f and f not in forms[:i]]


def _location_error(location: str, changed: set[str], root: str | None) -> tuple[str, str] | None:
    """``None`` when ``location`` names a changed file, else ``(kind, path)`` (pure).

    A location that opens with a changed path (:func:`_opens_with_changed`) is accepted
    first. Otherwise the tokens are judged in order: the first one that is, in any of its
    :func:`_location_forms` -- or in one with a git ``a/``/``b/`` prefix dropped -- a
    changed path accepts the location; the first one that is instead path-like
    (``pathcheck``'s rule) rejects it, naming its most specific path-like form, as
    ``"outside"`` or -- when that form has no ``/`` -- as ``"bare"`` (a basename is not a
    repo-relative path). A location with neither is ``("none", "")``.
    """
    if _opens_with_changed(location, changed, root):
        return None
    for raw in location.split():
        forms = _location_forms(raw, root)
        if any(f in changed or (f[:2] in _GIT_PREFIXES and f[2:] in changed) for f in forms):
            return None
        claimed = next((f for f in forms if is_path_claim(f)), None)
        if claimed is not None:
            return ("outside" if "/" in claimed else "bare"), claimed
    return "none", ""


def critic_location_errors(critic, changed_paths, review_root: str | None = None) -> list[str]:
    """Defects whose ``location`` names no path this run changed; ``[]`` means clean (pure).

    A location must OPEN with the file it concerns: its tokens are judged in order and
    the first one that names a changed path (exactly, after the normalisation of
    :func:`_location_forms`, which also makes an absolute path under the absolute
    ``review_root`` relative) accepts it -- so an extension-less or unknown-extension
    changed file such as ``Makefile`` or ``App.vue`` is accepted on its own name. The
    first token that is instead path-like (a ``/`` or a known extension) rejects the
    defect as located outside the change; a location with neither names no file path and
    is rejected too. ``changed_paths is None`` means the set could not be established:
    the check is skipped and ``[]`` returned (fail-open to the shape-only check). Errors
    name the defect id and the rejected path only -- never the allowed set. Never
    raises: a malformed critic or defect is ``enforce_critic_schema``'s to report, and is
    skipped here.
    """
    if changed_paths is None or not isinstance(critic, dict):
        return []
    defects = critic.get("defects")
    if not isinstance(defects, list):
        return []
    changed = {_norm_path(p) for p in changed_paths if isinstance(p, str)}
    root = os.path.normpath(review_root) if isinstance(review_root, str) and os.path.isabs(review_root) \
        else None
    errs: list[str] = []
    for i, df in enumerate(defects):
        if not isinstance(df, dict):
            continue
        did = df.get("id") if isinstance(df.get("id"), str) else "?"
        loc = df.get("location")
        found = _location_error(loc, changed, root) if isinstance(loc, str) else ("none", "")
        if found is None:
            continue
        kind, path = found
        if kind == "none" and isinstance(loc, str) and _CRITERION_REF in loc:
            errs.append(
                f"defects[{i}].location: defect {did[:_EXCERPT]!r} names a success criterion, "
                f"not a file (got {str(loc)[:_EXCERPT]!r}); a requirements-coverage or "
                f"missing-behaviour defect opens with the repo-relative path of the changed "
                f"file where that criterion belongs, e.g. "
                f"'src/mod.py (success_criteria[2] not implemented)'")
        elif kind == "none":
            errs.append(
                f"defects[{i}].location: defect {did[:_EXCERPT]!r} names no file path "
                f"(got {str(loc)[:_EXCERPT]!r}); open the location with the repo-relative "
                f"path of the changed file it concerns, e.g. 'src/mod.py:42'")
        elif kind == "bare":
            errs.append(
                f"defects[{i}].location: defect {did[:_EXCERPT]!r} is located in "
                f"{path[:_EXCERPT]!r}, which is not the repo-relative path of a file this run "
                f"changed; open the location with the repo-relative path of a file in the "
                f"captured diff, e.g. 'src/mod.py:42'")
        else:
            errs.append(
                f"defects[{i}].location: defect {did[:_EXCERPT]!r} is located in "
                f"{path[:_EXCERPT]!r}, which this run did not change; open the location with "
                f"the repo-relative path of a file in the captured diff")
    return errs


def _d(did: str, category: str, severity: str, location: str, fix: str) -> dict:
    """Build one defect in the canonical ``{id, category, severity, location, fix}`` shape."""
    return {
        "id": did,
        "category": category,
        "severity": severity,
        "location": location,
        "fix": fix,
    }


def lint_deliverable(
    changed_files: dict[str, str],
    test_files: dict[str, str],
    config: dict,
) -> list[dict]:
    """Deterministic, config-driven lint over a code change → MEDIUM-capped defects.

    Args:
        changed_files: mapping ``{path: text}`` of the changed **non-test** source
            files under review.
        test_files: mapping ``{path: text}`` of the changed **test** files (the
            caller selects these using ``config['test_glob']``).
        config: task-packet config. Recognized keys:
            ``debug_tokens`` (list[str]) — banned literal tokens (e.g. ``TODO``,
            ``FIXME``, ``XXX``, ``console.log``, ``print(``); scanned only over
            ``changed_files`` so legitimate prints in tests do not false-positive.
            ``test_glob`` (str) — used only for the fix message on a missing-test
            defect. Both are read from config, never hard-coded to a language.

    Returns:
        A list of defects. Debug-token hits are ``CODE-QUALITY``; a source change
        with no accompanying tests is ``TEST-ADEQUACY``. Every defect is capped
        at MEDIUM — a text heuristic never emits HIGH (V6). Iteration order is
        deterministic (files sorted by path, then line order, then config token
        order).
    """
    debug_tokens: list[str] = list(config.get("debug_tokens", []))
    test_glob: str = config.get("test_glob", "")
    defects: list[dict] = []
    counter = 0

    for path in sorted(changed_files):
        content = changed_files[path]
        for lineno, line in enumerate(content.splitlines(), start=1):
            for token in debug_tokens:
                if token and token in line:
                    counter += 1
                    defects.append(
                        _d(
                            f"LD{counter}",
                            "CODE-QUALITY",
                            _HEURISTIC_SEVERITY,
                            f"{path}:{lineno}",
                            f"Remove the debug/placeholder token {token!r} "
                            f"before this change is considered elite.",
                        )
                    )

    # TEST-ADEQUACY floor: a real source change with no test change at all.
    if changed_files and not test_files:
        counter += 1
        glob_hint = f" matching {test_glob!r}" if test_glob else ""
        defects.append(
            _d(
                f"LD{counter}",
                "TEST-ADEQUACY",
                _HEURISTIC_SEVERITY,
                sorted(changed_files)[0],
                f"Source changed but no test file{glob_hint} was added or "
                f"modified; add a test that asserts the new behavior and a "
                f"failure path.",
            )
        )

    return defects
