"""Installer ownership proof — A10 (#38); reused by the Codex/OpenCode migrations (B7, #46).

Before an installer moves a host path it did not just create, it must PROVE that an
earlier Atlas install made it. This module is that proof and nothing else: one public
seam, ``prove(path, receipt, managed_root=..., host_roots=...) -> Proof``. It reads
the filesystem and never changes it — no delete, no move, no subprocess — so a caller
can run it from a read-only ``plan`` as safely as from ``apply``.

A path is OWNED only when every clause holds:

1. The receipt (``~/.local/share/atlas-orchestrator/install.json``, written by
   ``scripts/atlasctl.py``) exists, parses,
   and has the shape of a completed install: an object whose ``checkout`` is an
   absolute string, ``current`` a hex Git object id, ``links`` a list of absolute
   strings, and ``status == "installed"``. Anything else is a SUSPICIOUS receipt
   ("invalid schema"). An ``installing`` receipt records an interrupted apply and
   proves nothing.
2. The receipt's recorded revision matches the managed checkout: ``current`` must
   equal the detached ``HEAD`` stored in ``<managed_root>/.git/HEAD`` ("hash
   mismatch" otherwise). atlasctl always checks out ``--detach``, so a symbolic or
   unreadable HEAD is itself a mismatch. This is read from the file, not from
   ``git``, so a hostile checkout cannot run code through a Git hook or config.
3. The receipt's ``checkout`` resolves to the same directory as ``managed_root``, and EVERY recorded link
   lies inside one of ``host_roots`` ("outside host roots"). One stray entry makes
   the whole receipt suspicious: a receipt that claims paths elsewhere is not
   trusted for any path.
4. ``path`` itself lies inside a host root and is ANCHORED: listed in ``links``, or
   one of the caller's ``legacy_paths``. The LEGACY ANCHOR exists because releases
   up to v4.9.0 recorded in ``links`` only the links that one apply CREATED, so any
   later apply rewrote ``links`` without them -- and so does every apply since, of
   any host. The anchor is therefore offered with ANY fully valid receipt, whatever
   wrote it (orchestrator decision, A10 round 3): the most likely real path is
   v4.9.0 twice, then a plain ``atlasctl apply``, then ``--hosts antigravity``. The
   Antigravity destination ``~/.gemini/config/plugins/atlas-orchestrator`` is the
   one fixed spelling atlasctl passes. It replaces only this clause — the receipt
   must still be fully valid (1-3) and the path must still pass 5 and 6, so the
   only extra thing it admits is a symlink at Atlas's own fixed destination that
   points into Atlas's own checkout; moving that into a recorded, restorable
   backup is harmless. ``Proof.reason`` names the anchor.
5. ``path`` is a symlink, and no ancestor from its parent up to and including the
   host root containing it is a symlink. (Ancestors ABOVE the host root — the home
   directory and its parents — are the caller's trust boundary: atlasctl already
   refuses a symlinked home through ``_safe_destination``.)
6. ``path`` resolves (strictly — a dangling link fails) to ``managed_root`` or a
   path inside it.

Every other outcome is UNOWNED with a reason naming the failed clause. The caller
removes nothing that is unowned and reports it.

Proof boundary, stated next to the proof (engineering rule 1.3): the receipt is a
plain file under the user's data home. Anyone who can write it can also write the
checkout's ``.git/HEAD``, so clause 2 detects accidental drift and stale receipts —
a receipt from another checkout or an edited revision — not a forger with the
user's own write access. That forger could equally delete the symlink by hand; the
proof keeps Atlas from moving what Atlas did not make, which is its whole job.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Iterable

_REVISION = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


@dataclasses.dataclass(frozen=True)
class Proof:
    """The verdict for one path: ``owned`` and, either way, the reason."""

    path: str
    owned: bool
    reason: str


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _containing_root(path: Path, roots: tuple[Path, ...]) -> Path | None:
    for root in roots:
        if _inside(path, root):
            return root
    return None


def _is_copy_receipt(value: dict) -> bool:
    return value.get("name") == "atlas-orchestrator-opencode-copy" or "files" in value


def _receipt_problem(receipt: Path, managed_root: Path,
                     roots: tuple[Path, ...]) -> tuple[str | None, dict]:
    """Return (problem, receipt value); problem is None for a valid receipt."""
    if not receipt.is_file():
        return "missing receipt: %s" % receipt, {}
    try:
        value = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "suspicious receipt: invalid schema: unreadable %s (%s)" % (receipt, exc), {}
    if not isinstance(value, dict):
        return "suspicious receipt: invalid schema: not an object", {}
    if _is_copy_receipt(value):
        source = value.get("source")
        files = value.get("files")
        config_root = value.get("config_root")
        checks = (
            (isinstance(value.get("schema"), int), "schema is not an integer"),
            (isinstance(value.get("name"), str) and bool(value["name"]), "name is not a string"),
            (isinstance(config_root, str) and os.path.isabs(config_root), "config_root is not an absolute path"),
            (isinstance(source, dict), "source is not an object"),
            (isinstance(source, dict) and isinstance(source.get("checkout"), str) and os.path.isabs(source["checkout"]),
             "source checkout is not an absolute path"),
            (isinstance(source, dict) and isinstance(source.get("revision"), str) and _REVISION.fullmatch(source["revision"]),
             "source revision is not a Git object id"),
            (isinstance(files, list), "files is not a list"),
        )
        for ok, message in checks:
            if not ok:
                return "suspicious receipt: invalid schema: " + message, value
        for item in files:
            if not (isinstance(item, dict) and isinstance(item.get("path"), str) and os.path.isabs(item["path"])
                    and isinstance(item.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                    and isinstance(item.get("size"), int) and item["size"] >= 0):
                return "suspicious receipt: invalid schema: malformed files entry", value
        if _containing_root(Path(os.path.normpath(config_root)), roots) is None:
            return "suspicious receipt: recorded path outside host roots: " + config_root, value
        stray = sorted(item["path"] for item in files
                       if _containing_root(Path(os.path.normpath(item["path"])), roots) is None)
        if stray:
            return "suspicious receipt: recorded path outside host roots: " + ", ".join(stray), value
        if Path(source["checkout"]).resolve() != managed_root.resolve():
            return ("suspicious receipt: checkout %s is not the managed root %s"
                    % (source["checkout"], managed_root)), value
        try:
            head = (managed_root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        except OSError:
            head = ""
        if head != source["revision"]:
            return ("suspicious receipt: hash mismatch: receipt records %s, checkout HEAD is %s"
                    % (source["revision"], head or "unreadable")), value
        return None, value

    links = value.get("links")
    checks = (
        (isinstance(value.get("checkout"), str) and os.path.isabs(value["checkout"]),
         "checkout is not an absolute path"),
        (isinstance(value.get("current"), str) and _REVISION.fullmatch(value["current"]),
         "current is not a Git object id"),
        (isinstance(links, list) and all(isinstance(item, str) and os.path.isabs(item)
                                         for item in links),
         "links is not a list of absolute paths"),
        (value.get("status") == "installed", "status is not 'installed'"),
    )
    for ok, message in checks:
        if not ok:
            return "suspicious receipt: invalid schema: " + message, value
    if Path(value["checkout"]).resolve() != managed_root.resolve():
        return ("suspicious receipt: checkout %s is not the managed root %s"
                % (value["checkout"], managed_root)), value
    stray = sorted(item for item in links
                   if _containing_root(Path(os.path.normpath(item)), roots) is None)
    if stray:
        return "suspicious receipt: recorded path outside host roots: " + ", ".join(stray), value
    try:
        head = (managed_root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        head = ""
    if head != value["current"]:
        return ("suspicious receipt: hash mismatch: receipt records %s, checkout HEAD is %s"
                % (value["current"], head or "unreadable")), value
    return None, value


def prove(path: str | os.PathLike, receipt: str | os.PathLike, *,
          managed_root: str | os.PathLike,
          host_roots: Iterable[str | os.PathLike],
          legacy_paths: Iterable[str | os.PathLike] = ()) -> Proof:
    """Decide whether ``path`` is provably an Atlas-made link. Never mutates anything.

    ``legacy_paths`` are fixed destinations an older release created at a known
    spelling but did not keep in ``links`` (clause 4 is replaced by the LEGACY
    ANCHOR for them; every other clause still applies in full).
    """
    candidate = Path(os.path.normpath(os.path.abspath(path)))
    managed = Path(os.path.normpath(os.path.abspath(managed_root)))
    roots = tuple(Path(os.path.normpath(os.path.abspath(root))) for root in host_roots)
    legacy = {Path(os.path.normpath(os.path.abspath(item))) for item in legacy_paths}

    def unowned(reason: str) -> Proof:
        return Proof(str(candidate), False, reason)

    problem, value = _receipt_problem(Path(receipt), managed, roots)
    if problem:
        return unowned(problem)
    root = _containing_root(candidate, roots)
    if root is None:
        return unowned("path is outside host roots")

    parent = candidate.parent
    while True:
        if parent.is_symlink():
            return unowned("symlinked parent: %s" % parent)
        if parent == root or parent == parent.parent:
            break
        parent = parent.parent

    if _is_copy_receipt(value):
        listed_skills = {os.path.normpath(s["path"]) for s in value.get("skills", [])
                         if isinstance(s, dict) and "path" in s}
        listed_agents = {os.path.normpath(a["path"]) for a in value.get("agents", [])
                         if isinstance(a, dict) and "path" in a}
        recorded_files = {os.path.normpath(f["path"]): f["sha256"]
                          for f in value.get("files", []) if isinstance(f, dict) and "path" in f}
        cand_str = str(candidate)
        in_skills = cand_str in listed_skills
        in_agents = cand_str in listed_agents
        in_files = cand_str in recorded_files
        is_parent_of_files = any(f.startswith(cand_str + os.sep) for f in recorded_files)

        if not (in_skills or in_agents or in_files or is_parent_of_files):
            return unowned("not listed in the receipt")

        if candidate.is_dir() and not candidate.is_symlink():
            dir_prefix = cand_str + os.sep
            expected_in_dir = {p: h for p, h in recorded_files.items() if p.startswith(dir_prefix)}
            if not expected_in_dir:
                return unowned("copied directory has no files recorded in receipt")
            actual_files = [p for p in candidate.rglob("*") if p.is_file() or p.is_symlink()]
            actual_paths = {os.path.normpath(str(p)) for p in actual_files}
            extra = actual_paths - set(expected_in_dir.keys())
            missing = set(expected_in_dir.keys()) - actual_paths
            if extra or missing:
                details = []
                if extra:
                    details.append("extra files: " + ", ".join(sorted(extra)))
                if missing:
                    details.append("missing files: " + ", ".join(sorted(missing)))
                return unowned("copied directory has " + "; ".join(details))
            for p in actual_files:
                if p.is_symlink():
                    return unowned("copied directory contains symlink: %s" % p)
                try:
                    content = p.read_bytes()
                except OSError as exc:
                    return unowned("unreadable file in copied directory: %s (%s)" % (p, exc))
                digest = hashlib.sha256(content).hexdigest()
                if digest != expected_in_dir.get(os.path.normpath(str(p))):
                    return unowned("copied directory has modified file: %s" % p)
            return Proof(str(candidate), True, "anchor: opencode copy manifest; hashes match")

        if candidate.is_file() and not candidate.is_symlink():
            if cand_str not in recorded_files:
                return unowned("not listed in the receipt's files")
            try:
                content = candidate.read_bytes()
            except OSError as exc:
                return unowned("unreadable file: %s (%s)" % (candidate, exc))
            digest = hashlib.sha256(content).hexdigest()
            if digest != recorded_files[cand_str]:
                return unowned("file hash mismatch: %s" % candidate)
            return Proof(str(candidate), True, "anchor: opencode copy manifest; hash matches")

        if candidate.is_symlink():
            return unowned("expected copy, found symlink")

        return unowned("not a regular file or directory")

    if str(candidate) in {os.path.normpath(item) for item in value["links"]}:
        anchor_name = "receipt links"
    elif candidate in legacy:
        anchor_name = "legacy fixed destination"
    else:
        return unowned("not listed in the receipt's links")
    if not candidate.is_symlink():
        return unowned("not a symlink")
    try:
        target = candidate.resolve(strict=True)
        anchor = managed.resolve(strict=True)
    except OSError:
        return unowned("symlink resolves outside the managed root (dangling)")
    if not _inside(target, anchor):
        return unowned("symlink resolves outside the managed root: %s" % target)
    return Proof(str(candidate), True, "anchor: %s; valid receipt; resolves inside %s"
                 % (anchor_name, managed))
