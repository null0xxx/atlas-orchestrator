#!/usr/bin/env python3
"""Check artifact file naming conventions across the atlas-orchestrator tree.

Migrated from the Track A ``check-artifact-naming.py`` (renamed to an importable
underscore module). Structural rules for every ``.md`` artifact: ``.md``
extension, all-lowercase, kebab-case stem, no generic stem. The legacy
``analysis/``-``design/`` recommended-prefix warnings are retained so the rule
engine stays backward-compatible.

Two behavioural changes for atlas-orchestrator:

* **Explicit exclusion set (DS-9):** ``README.md``, ``SKILL.md``, ``LICENSE``,
  ``Makefile`` and ``PLAN.md`` are project fixtures whose names are fixed by
  convention; they are exempt from every rule so uppercase docs never fail CI.
* **Nested-subdirectory fix:** the old ``main`` iterated a single directory level
  and *silently skipped* any subdirectory, so nested ``.md`` files went
  unchecked. ``main`` now walks the tree recursively.

Plus one walk-level exemption for skill packages:

* **Skill-package exemption:** a directory containing a ``SKILL.md`` at a
  declared package root (``skillpkgs.PACKAGE_ROOTS``: the first-party skills and
  their host copies, the generated host bundles, and the pinned upstream
  references) holds payload markdown (e.g.
  ``references/upstream-skills/codebase-design/DEEPENING.md``) that is
  third-party data or generated output, not a project artifact — the walk does
  not descend into it. The exemption lives in the shared walk
  (``scripts/skillpkgs.py``) ONLY; :func:`check_file` stays pure per-path.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

# When run directly as ``python3 scripts/check_artifact_naming.py`` the
# interpreter puts ``scripts/`` (not the repo root) on ``sys.path[0]``, so
# ``from scripts import ...`` would fail. Put the plugin root on the path so
# the package imports resolve both when run directly and when imported as
# ``scripts.check_artifact_naming`` (a no-op then).
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import skillpkgs  # noqa: E402  (path shim precedes this import)

# Project fixtures whose filenames are fixed by convention — exempt from all
# naming rules (DS-9) so uppercase docs (README.md, SKILL.md, …) never fail CI.
EXCLUSION_SET = {"README.md", "SKILL.md", "LICENSE", "Makefile", "PLAN.md", "AGENTS.md",
                 "CHANGELOG.md", "GLOSSARY.md",
                 # GitHub's community-health files. These are NOT a style
                 # preference to be overridden: GitHub surfaces each one only at
                 # this exact uppercase name, so "fixing" the name silently
                 # disables the feature (the security-reporting link, the
                 # contributing banner, the code-of-conduct notice). Renaming
                 # them is damage, and a gate must never ask for damage.
                 "CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md",
                 "SUPPORT.md", "GOVERNANCE.md", "PULL_REQUEST_TEMPLATE.md"}


def convention_is_owned_by(review_root) -> bool:
    """True iff ``review_root`` IS the repository that declares this convention.

    R1. The rules above are *this project's* — lowercase, kebab-case, no generic
    stems. A foreign repository never agreed to them, and there is no naming rule
    that is safe to impose on an arbitrary repo: `lowercase` is wrong for GitHub's
    health files, `kebab-case` is wrong for the `snake_case` most Python projects
    use, and `notes.md` is a deliberate filename in many. So these rules may
    *block* only here; elsewhere their findings are advisory.

    This matters more than tidiness. ``floorsynth.synth_docs``'s ``fix`` string is
    handed to the REFINE loop as a TRUSTED instruction to an autonomous coder, so a
    finding against a foreign repo used to mean "rename the user's files".

    Ownership is decided by real path against ``ATLAS_PLUGIN_ROOT``, which the
    plugin's own SessionStart hook exports and a target repository cannot set.

    FAILS SAFE, deliberately: an unset or unresolvable root returns ``False``, i.e.
    advisory. The cost of a false ``False`` is lost enforcement on this repo; the
    cost of a false ``True`` is a manufactured CRITICAL on honest work in someone
    else's. Those are not symmetric.

    PROOF BOUNDARY: a review of THIS repo inside an isolated worktree has a
    different real path and is classified foreign. Enforcement degrades there; a
    RED is never manufactured there.
    """
    declared = os.environ.get("ATLAS_PLUGIN_ROOT")
    if not declared:
        return False
    try:
        return os.path.realpath(review_root) == os.path.realpath(declared)
    except (OSError, ValueError, TypeError):
        return False

# Files predating these conventions: exempt from recommended-prefix warnings but
# still bound by the structural rules (lowercase, kebab-case, .md, non-generic).
GRANDFATHERED = {
    "analysis/kimi-architecture-spec.md",
    "analysis/validation-resume-checklist.md",
    "analysis/validation-parallel-explore.md",
    "analysis/validation-multifile-coder.md",
    "analysis/artifact-index.md",
    "analysis/compact-ready-state.md",
    "analysis/post-compact-state-repair.md",
    "design/verified-constraints-and-build-strategy.md",
    "design/track-a-overlay-architecture.md",
    "design/session-state.md",
    "design/next-step-brief.md",
    "design/artifact-conventions.md",
    "design/plan-first-real-task.md",
}

GENERIC_NAMES = {"notes", "temp", "draft", "misc"}

# Valid kebab-case: lowercase letters/digits separated by single hyphens.
KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

PREFIX_PATTERNS = {
    "analysis": (
        re.compile(r"^(explore|test|background|exec)-"),
        ["explore-", "test-", "background-", "exec-"],
    ),
    "design": (re.compile(r"^(plan|decisions)-"), ["plan-", "decisions-"]),
}

# Directory segments never walked when scanning the tree.
_SKIP_SEGMENTS = {
    ".git",
    "__pycache__",
    "node_modules",
    ".superpowers",
    ".atlas",
    ".atl",
    ".scratch",
    "graphify-out",
}


def check_file(project_root: Path, rel_path: str) -> tuple[list[str], list[str]]:
    """Return ``(errors, warnings)`` for a single artifact path.

    ``rel_path`` is a repo-relative POSIX path. Files whose basename is in
    :data:`EXCLUSION_SET` are exempt from every rule and return no findings.
    """
    errors: list[str] = []
    warnings: list[str] = []
    path = project_root / rel_path
    name = path.name
    stem = path.stem

    if name in EXCLUSION_SET:
        return errors, warnings

    if not name.endswith(".md"):
        errors.append(f"{rel_path}: must use '.md' extension")
        return errors, warnings

    if name != name.lower():
        errors.append(f"{rel_path}: filename must be all lowercase")

    if not KEBAB_RE.match(stem):
        errors.append(
            f"{rel_path}: filename must be kebab-case "
            "(lowercase letters, digits, single hyphens)"
        )

    if stem in GENERIC_NAMES:
        errors.append(f"{rel_path}: generic filename '{stem}.md' is not allowed")

    folder = path.parent.name
    if folder in PREFIX_PATTERNS and rel_path not in GRANDFATHERED:
        pattern, expected = PREFIX_PATTERNS[folder]
        if not pattern.match(stem):
            warnings.append(
                f"{rel_path}: recommended prefix missing "
                f"(expected one of: {', '.join(expected)})"
            )

    return errors, warnings


def _iter_markdown(project_root: Path):
    """Yield repo-relative POSIX paths of every ``.md`` file (recursive).

    Walks the whole tree (fixing the legacy single-level skip of nested
    subdirectories) via the shared skill-package-aware walk
    (:func:`skillpkgs.walk_markdown` — a skill package's payload markdown is
    never scanned) and layers this gate's deterministic ordering on top.
    """
    yield from sorted(skillpkgs.walk_markdown(project_root, _SKIP_SEGMENTS))


def main(argv: list[str] | None = None) -> int:
    """CLI: scan the tree recursively; fail on any naming violation."""
    parser = argparse.ArgumentParser(
        description="Check artifact naming conventions across the atlas-orchestrator tree."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Project root directory (default: current working directory)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as fatal errors (default: false)",
    )
    args = parser.parse_args(argv)

    project_root = args.root.resolve()
    errors: list[str] = []
    warnings: list[str] = []

    for rel_path in _iter_markdown(project_root):
        file_errors, file_warnings = check_file(project_root, rel_path)
        errors.extend(file_errors)
        warnings.extend(file_warnings)

    for warning in warnings:
        sys.stderr.write(f"WARNING: {warning}\n")
    for error in errors:
        sys.stderr.write(f"ERROR: {error}\n")

    if errors:
        sys.stderr.write(f"\n{len(errors)} naming violation(s) found.\n")
        return 1

    if args.strict and warnings:
        sys.stderr.write(
            f"\n{len(warnings)} naming warning(s) found "
            "(treated as fatal in strict mode).\n",
        )
        return 1

    sys.stdout.write("All checked artifact files conform to naming conventions.\n")
    if warnings:
        sys.stdout.write(f"{len(warnings)} prefix warning(s).\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
