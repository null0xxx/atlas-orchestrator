"""Shared skill-package-aware markdown walk for the two doc gates.

A skill package is a directory holding a ``SKILL.md`` AT A DECLARED PACKAGE ROOT
(:data:`PACKAGE_ROOTS`). Its payload markdown is not hand-written project
documentation -- it is either third-party data (the pinned Matt Pocock Skills
under ``references/upstream-skills/<name>/``, whose upstream file names such as
``DEEPENING.md`` are not ours to rename) or generated host output (each host's
rendered copy of a first-party skill, and the Antigravity bundle's split stage
files) -- so neither the artifact-naming gate (``scripts/check_artifact_naming.py``)
nor the inventory-drift gate (``scripts/inventory_drift.py``) descends into it. That
walk lived hand-copied in both gates and had already drifted in detail; this module
owns it ONCE. Consumers layer their own logic on top (sorting, tracked-doc
filtering); per-file decisions stay in the consumer modules.

B9 (#48) narrowed the exemption. It used to cover ANY directory holding a
``SKILL.md``, because 114 vendored packages lived under ``skills/``. With that
catalogue removed, an undeclared ``SKILL.md`` (a stale ``runtimes/<host>/catalogue/``
tree, or one dropped beside a first-party doc) exempts nothing: the gates then see
its markdown like any other doc. The change can only make the gates stricter.

:func:`is_package_dir` and :func:`is_package_root` are pure; :func:`walk_markdown`
is a filesystem READER.
"""
from __future__ import annotations

import fnmatch
import os
import pathlib

#: Where a skill package may live, as repo-relative patterns over the package
#: directory itself; each ``*`` matches exactly one path segment
#: (:func:`is_package_root`). First-party skills and their host copies, the
#: generated host bundles, and the pinned upstream references -- in the repository
#: and as a bundle carries them at the same relative path (B10d, #54).
PACKAGE_ROOTS: tuple[str, ...] = (
    "skills/*",
    "runtimes/*/skill/*",
    "dist/*/skills/*",
    "references/upstream-skills/*",
    "dist/*/references/upstream-skills/*",
)


def is_package_dir(filenames) -> bool:
    """True iff a directory listing holds a SKILL.md."""
    return "SKILL.md" in filenames


def is_package_root(rel: str) -> bool:
    """True iff the repo-relative directory ``rel`` is at a declared package root."""
    parts = pathlib.PurePosixPath(rel).parts
    for pattern in PACKAGE_ROOTS:
        wanted = pathlib.PurePosixPath(pattern).parts
        if len(parts) == len(wanted) and all(
                fnmatch.fnmatchcase(part, want) for part, want in zip(parts, wanted)):
            return True
    return False


def walk_markdown(root, skip_segments):
    """Yield repo-relative POSIX paths of every non-exempt ``.md`` file.

    Walks ``root`` top-down, pruning any directory segment in ``skip_segments``
    and never descending into a skill package (a directory holding a ``SKILL.md``
    at a declared package root). Yields in walk order: sorting and tracked-doc
    filtering are consumer logic layered on top.
    """
    root = pathlib.Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_segments]
        here = pathlib.Path(dirpath)
        if is_package_dir(filenames) and is_package_root(here.relative_to(root).as_posix()):
            dirnames[:] = []  # skill package -- payload .md is data, not a project doc
            continue
        for filename in filenames:
            if filename.endswith(".md"):
                yield (here / filename).relative_to(root).as_posix()
