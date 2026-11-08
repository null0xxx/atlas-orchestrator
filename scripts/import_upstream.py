"""Import and verification tool for pinned Matt Pocock Skills (ticket B1, #40).

Manages the non-discoverable reference tree under ``references/upstream-skills/``
holding the 7 pinned skills: ``tdd``, ``diagnosing-bugs``, ``codebase-design``,
``code-review``, ``research``, ``domain-modeling``, and ``grilling`` from
``mattpocock/skills`` tag ``v1.3.2`` (commit ``d1478fcb140db0b93c0c8df17bcfd311844749d0``),
along with referenced files and the upstream MIT ``LICENSE``.

Codex UI metadata (``agents/openai.yaml``) is strictly excluded.

CLI:
    python3 scripts/import_upstream.py --verify [--tree references/upstream-skills]
    python3 scripts/import_upstream.py [--source <dir-or-repo>] [--tree references/upstream-skills] [--allow-dirty]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import validate  # noqa: E402

PINNED_REPO = "https://github.com/mattpocock/skills.git"
PINNED_TAG = "v1.3.2"
PINNED_COMMIT = "d1478fcb140db0b93c0c8df17bcfd311844749d0"

PINNED_SKILLS: tuple[str, ...] = (
    "code-review",
    "codebase-design",
    "diagnosing-bugs",
    "domain-modeling",
    "grilling",
    "research",
    "tdd",
)

DEFAULT_DEST = _ROOT / "references" / "upstream-skills"

# Canonical map: source repo path -> destination relative path under references/upstream-skills/
SOURCE_FILE_MAP: dict[str, str] = {
    "LICENSE": "LICENSE",
    "skills/engineering/code-review/SKILL.md": "code-review/SKILL.md",
    "skills/engineering/codebase-design/SKILL.md": "codebase-design/SKILL.md",
    "skills/engineering/codebase-design/DEEPENING.md": "codebase-design/DEEPENING.md",
    "skills/engineering/codebase-design/DESIGN-IT-TWICE.md": "codebase-design/DESIGN-IT-TWICE.md",
    "skills/engineering/diagnosing-bugs/SKILL.md": "diagnosing-bugs/SKILL.md",
    "skills/engineering/diagnosing-bugs/scripts/hitl-loop.template.sh": "diagnosing-bugs/scripts/hitl-loop.template.sh",
    "skills/engineering/domain-modeling/SKILL.md": "domain-modeling/SKILL.md",
    "skills/engineering/domain-modeling/ADR-FORMAT.md": "domain-modeling/ADR-FORMAT.md",
    "skills/engineering/domain-modeling/GLOSSARY-FORMAT.md": "domain-modeling/GLOSSARY-FORMAT.md",
    "skills/productivity/grilling/SKILL.md": "grilling/SKILL.md",
    "skills/engineering/research/SKILL.md": "research/SKILL.md",
    "skills/engineering/tdd/SKILL.md": "tdd/SKILL.md",
    "skills/engineering/tdd/mocking.md": "tdd/mocking.md",
    "skills/engineering/tdd/tests.md": "tdd/tests.md",
}


def plan_import(source_map: dict[str, bytes]) -> dict[str, bytes]:
    """Pure planning function: maps source bytes to destination paths.

    Excludes any file named ``openai.yaml``. Raises ``ValueError`` if any required
    source file is missing from ``source_map``.
    """
    dest_map: dict[str, bytes] = {}
    missing: list[str] = []
    for src, dest in SOURCE_FILE_MAP.items():
        if src not in source_map:
            missing.append(src)
            continue
        if dest.endswith("openai.yaml") or src.endswith("openai.yaml"):
            continue
        dest_map[dest] = source_map[src]

    if missing:
        raise ValueError(f"Missing required upstream source files: {missing}")

    return dest_map


def build_provenance(
    file_bytes_map: dict[str, bytes],
    repo: str = PINNED_REPO,
    tag: str = PINNED_TAG,
    commit: str = PINNED_COMMIT,
) -> dict:
    """Pure reader: build provenance document from destination file map."""
    all_files: list[dict] = []
    skill_groups: dict[str, list[dict]] = {name: [] for name in PINNED_SKILLS}

    for relpath in sorted(file_bytes_map.keys()):
        content = file_bytes_map[relpath]
        sha = hashlib.sha256(content).hexdigest()
        file_entry = {
            "path": relpath,
            "sha256": sha,
            "bytes": len(content),
        }
        all_files.append(file_entry)

        # Check which skill directory this file belongs to
        parts = relpath.split("/", 1)
        if len(parts) == 2 and parts[0] in skill_groups:
            skill_groups[parts[0]].append(file_entry)

    skills_list: list[dict] = []
    for name in sorted(PINNED_SKILLS):
        skills_list.append({
            "name": name,
            "dir": name,
            "files": skill_groups[name],
        })

    return {
        "repository": repo,
        "tag": tag,
        "commit": commit,
        "skill_count": len(PINNED_SKILLS),
        "file_count": len(all_files),
        "files": all_files,
        "skills": skills_list,
    }


def validate_provenance(doc: dict) -> list[str]:
    """Validate a provenance document against canonical schemas."""
    errors = validate.validate(doc, "upstream-provenance")
    if errors:
        return errors

    for skill in doc.get("skills", []):
        s_errs = validate.validate(skill, "upstream-provenance-skill")
        for e in s_errs:
            errors.append(f"skill '{skill.get('name', '?')}': {e}")

    for file_entry in doc.get("files", []):
        f_errs = validate.validate(file_entry, "upstream-provenance-file")
        for e in f_errs:
            errors.append(f"file '{file_entry.get('path', '?')}': {e}")

    return errors


def verify_upstream(
    tree_root: pathlib.Path,
    provenance_doc: dict | None = None,
) -> list[str]:
    """Pure reader: verify references/upstream-skills tree against provenance.json.

    Returns [] when fully intact. Detects:
    - Missing provenance.json or schema violation
    - Tag or commit mismatch
    - Missing files
    - Byte-size drift
    - Hash drift
    - Extra files not listed in provenance
    - Forbidden metadata files (openai.yaml)
    - Extra package directories not listed in skills
    """
    tree_root = pathlib.Path(tree_root)
    mismatches: list[str] = []

    prov_file = tree_root / "provenance.json"
    if provenance_doc is None:
        if not prov_file.is_file():
            return [f"missing provenance.json: {prov_file}"]
        try:
            provenance_doc = json.loads(prov_file.read_text(encoding="utf-8"))
        except Exception as exc:
            return [f"invalid json in {prov_file}: {exc}"]

    schema_errors = validate_provenance(provenance_doc)
    if schema_errors:
        return [f"provenance schema error: {e}" for e in schema_errors]

    if provenance_doc.get("tag") != PINNED_TAG:
        mismatches.append(
            f"tag mismatch: recorded={provenance_doc.get('tag')} expected={PINNED_TAG}"
        )
    if provenance_doc.get("commit") != PINNED_COMMIT:
        mismatches.append(
            f"commit mismatch: recorded={provenance_doc.get('commit')} expected={PINNED_COMMIT}"
        )

    recorded_files: set[str] = set()
    for entry in provenance_doc.get("files", []):
        rel = entry.get("path", "")
        recorded_files.add(rel)
        target = tree_root / rel
        if not target.is_file():
            mismatches.append(f"missing file: {rel}")
            continue
        data = target.read_bytes()
        if len(data) != entry.get("bytes"):
            mismatches.append(
                f"byte-size drift: {rel} (recorded={entry.get('bytes')} disk={len(data)})"
            )
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            mismatches.append(f"hash drift: {rel}")

    recorded_skills = {s.get("name") for s in provenance_doc.get("skills", [])}

    # Sweep for extra files on disk and check forbidden files
    for path in sorted(tree_root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(tree_root).as_posix()
            if rel == "provenance.json":
                continue
            if path.name == "openai.yaml" or rel.endswith("/openai.yaml"):
                mismatches.append(f"forbidden metadata file: {rel}")
            elif rel not in recorded_files:
                mismatches.append(f"extra file: {rel}")

    # Sweep for extra directories
    for child in sorted(tree_root.iterdir()):
        if child.is_dir():
            if child.name not in recorded_skills:
                mismatches.append(f"extra package dir: {child.name}")

    return mismatches


_GIT_CLEAN = "clean"
_GIT_DIRTY = "dirty"
_GIT_ABSENT = "absent"
_GIT_UNREADABLE = "unreadable"


def _dirty_subtree(root: pathlib.Path, pathspecs: list[str]) -> tuple[str, list[str]]:
    """Check git status for target pathspecs."""
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode != 0 or r.stdout.strip() != "true":
            return _GIT_ABSENT, []
    except (FileNotFoundError, subprocess.SubprocessError):
        return _GIT_ABSENT, []

    cmd = ["git", "-C", str(root), "status", "--porcelain", "--"] + pathspecs
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return _GIT_UNREADABLE, []
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        return (_GIT_DIRTY if lines else _GIT_CLEAN), lines
    except (FileNotFoundError, subprocess.SubprocessError):
        return _GIT_UNREADABLE, []


def extract_from_git_repo(
    repo_path: pathlib.Path,
    commit: str = PINNED_COMMIT,
    tag: str = PINNED_TAG,
) -> dict[str, bytes]:
    """Read all source files from git object store at the given commit and prove tag."""
    repo_path = pathlib.Path(repo_path)

    # 1. Verify tag resolves to expected commit
    tag_cmd = ["git", "-C", str(repo_path), "rev-parse", f"{tag}^{{commit}}"]
    tag_res = subprocess.run(tag_cmd, capture_output=True, text=True)
    if tag_res.returncode == 0:
        tag_sha = tag_res.stdout.strip()
        if tag_sha != commit:
            raise ValueError(
                f"Tag '{tag}' in {repo_path} resolves to {tag_sha}, expected commit {commit}"
            )
    else:
        # Fall back to checking commit directly if tag ref is not local
        rev_cmd = ["git", "-C", str(repo_path), "rev-parse", f"{commit}^{{commit}}"]
        r = subprocess.run(rev_cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise ValueError(f"Git repo at {repo_path} cannot resolve tag {tag} or commit {commit}")
        resolved_sha = r.stdout.strip()
        if resolved_sha != commit:
            raise ValueError(f"Resolved SHA {resolved_sha} does not match expected {commit}")

    source_map: dict[str, bytes] = {}
    for src in SOURCE_FILE_MAP.keys():
        show_cmd = ["git", "-C", str(repo_path), "show", f"{commit}:{src}"]
        res = subprocess.run(show_cmd, capture_output=True)
        if res.returncode != 0:
            raise ValueError(f"Failed to extract {src} from git commit {commit}")
        source_map[src] = res.stdout

    return source_map


def find_default_source_repo() -> pathlib.Path | None:
    """Find a local clone or cached repository of mattpocock/skills."""
    env_path = os.getenv("ATLAS_UPSTREAM_SKILLS_REPO")
    if env_path and pathlib.Path(env_path).is_dir():
        return pathlib.Path(env_path)

    candidates = [
        pathlib.Path.home() / ".gemini" / "config" / "plugins" / "mattpocock-skills",
        pathlib.Path.home() / ".config" / "opencode" / "mattpocock-skills",
    ]
    for c in candidates:
        if c.is_dir() and (c / ".git").is_dir():
            return c
    return None


def write_tree(dest_map: dict[str, bytes], out_dir: pathlib.Path, provenance: dict) -> None:
    """Write files and provenance.json atomically to out_dir via sibling temp dir."""
    out_dir = pathlib.Path(out_dir)
    parent = out_dir.parent
    parent.mkdir(parents=True, exist_ok=True)

    # Build full tree in sibling temp dir first
    tmp = pathlib.Path(tempfile.mkdtemp(prefix=f".{out_dir.name}-tmp-", dir=parent))
    try:
        for rel, data in dest_map.items():
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            if rel.endswith(".sh"):
                p.chmod(0o755)
            else:
                p.chmod(0o644)

        prov_bytes = (json.dumps(provenance, indent=2, sort_keys=True) + "\n").encode("utf-8")
        prov_path = tmp / "provenance.json"
        prov_path.write_bytes(prov_bytes)
        prov_path.chmod(0o644)

        # Move files into out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for rel in sorted(dest_map.keys()):
            target = out_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).replace(target)

        # Atomically replace provenance.json last
        (tmp / "provenance.json").replace(out_dir / "provenance.json")
    finally:
        # Clean up temp dir
        if tmp.exists():
            for p in sorted(tmp.rglob("*"), reverse=True):
                if p.is_file() or p.is_symlink():
                    p.unlink(missing_ok=True)
                elif p.is_dir():
                    try:
                        p.rmdir()
                    except OSError:
                        pass
            try:
                tmp.rmdir()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint: import or verify upstream skills."""
    parser = argparse.ArgumentParser(
        description="Import or verify pinned Matt Pocock Skills."
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify the on-disk tree against provenance.json and pinned invariants.",
    )
    parser.add_argument(
        "--tree",
        "--out",
        dest="tree",
        type=pathlib.Path,
        default=DEFAULT_DEST,
        help="Target reference tree directory (default: references/upstream-skills).",
    )
    parser.add_argument(
        "--source",
        type=pathlib.Path,
        default=None,
        help="Source git repository or directory for mattpocock/skills.",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow import even if destination paths are dirty in git.",
    )
    args = parser.parse_args(argv)

    dest_dir = args.tree.resolve()

    if args.verify:
        mismatches = verify_upstream(dest_dir)
        if mismatches:
            for m in mismatches:
                sys.stderr.write(f"upstream-skills verify: {m}\n")
            return 1
        prov_file = dest_dir / "provenance.json"
        prov = json.loads(prov_file.read_text(encoding="utf-8")) if prov_file.is_file() else {}
        file_count = len(prov.get("files", []))
        skill_count = len(prov.get("skills", []))
        sys.stdout.write(
            f"upstream-skills: verified {file_count} files across {skill_count} skills at tag {PINNED_TAG} ({PINNED_COMMIT[:7]})\n"
        )
        return 0

    # Import mode
    source_repo = args.source or find_default_source_repo()
    if not source_repo:
        sys.stderr.write(
            "upstream-skills: no source repository found. Pass --source <path-to-mattpocock/skills>\n"
        )
        return 2

    # Check git dirty state
    rel_dest = dest_dir.relative_to(_ROOT).as_posix() if _ROOT in dest_dir.parents else str(dest_dir)
    state, dirty_lines = _dirty_subtree(_ROOT, [rel_dest])
    if state == _GIT_DIRTY and not args.allow_dirty:
        sys.stderr.write(
            f"upstream-skills: destination {rel_dest} has dirty files in git:\n"
        )
        for ln in dirty_lines:
            sys.stderr.write(f"  {ln}\n")
        sys.stderr.write("Commit or stash changes, or re-run with --allow-dirty\n")
        return 2
    if state == _GIT_UNREADABLE and not args.allow_dirty:
        sys.stderr.write(
            f"upstream-skills: git status failed over {rel_dest}; refusing write without --allow-dirty\n"
        )
        return 2

    try:
        source_map = extract_from_git_repo(source_repo, commit=PINNED_COMMIT, tag=PINNED_TAG)
        dest_map = plan_import(source_map)
        provenance = build_provenance(dest_map, repo=PINNED_REPO, tag=PINNED_TAG, commit=PINNED_COMMIT)
        write_tree(dest_map, dest_dir, provenance)
    except Exception as exc:
        sys.stderr.write(f"upstream-skills import failed: {exc}\n")
        return 2

    # Verify what was written
    mismatches = verify_upstream(dest_dir)
    if mismatches:
        for m in mismatches:
            sys.stderr.write(f"upstream-skills post-write verify failed: {m}\n")
        return 1

    file_count = len(provenance.get("files", []))
    skill_count = len(provenance.get("skills", []))
    sys.stdout.write(
        f"upstream-skills: imported {file_count} files across {skill_count} skills into {dest_dir} (tag {PINNED_TAG}, commit {PINNED_COMMIT[:7]})\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
