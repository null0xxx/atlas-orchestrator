"""Unit tests for scripts/import_upstream.py (Matt Pocock Skills import & provenance).

Covers:
- Pinned constants (repo, tag v1.3.2, commit d1478fcb140db0b93c0c8df17bcfd311844749d0)
- Pure manifest planning and openai.yaml exclusion (Seam 3)
- Provenance construction and schema validation
- Host discovery boundary invariants (Seam 2)
- Upstream verification reader and drift detection (Seam 1)
- Committed-tree integrity
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import hostbundle, import_upstream, validate

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _clone_has_commit(source: pathlib.Path, commit: str = import_upstream.PINNED_COMMIT) -> bool:
    """True iff the git clone at ``source`` holds ``commit`` as a commit object (read-only).

    ``git cat-file -e`` only reads the object store: nothing is fetched and nothing in
    the clone is written. A directory that is not a git repository, a missing git, or a
    clone fetched without the pinned tag all read as False.
    """
    try:
        proc = subprocess.run(["git", "-C", str(source), "cat-file", "-e", f"{commit}^{{commit}}"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _make_synthetic_files() -> dict[str, bytes]:
    """Helper: returns valid synthetic destination file map for tests."""
    return {
        "LICENSE": b"mit license bytes",
        "code-review/SKILL.md": b"review bytes",
        "codebase-design/SKILL.md": b"design bytes",
        "codebase-design/DEEPENING.md": b"deepening bytes",
        "codebase-design/DESIGN-IT-TWICE.md": b"twice bytes",
        "diagnosing-bugs/SKILL.md": b"diagnose bytes",
        "diagnosing-bugs/scripts/hitl-loop.template.sh": b"hitl bytes",
        "domain-modeling/SKILL.md": b"modeling bytes",
        "domain-modeling/ADR-FORMAT.md": b"adr bytes",
        "domain-modeling/GLOSSARY-FORMAT.md": b"glossary bytes",
        "grilling/SKILL.md": b"grilling bytes",
        "research/SKILL.md": b"research bytes",
        "tdd/SKILL.md": b"tdd bytes",
        "tdd/mocking.md": b"mocking bytes",
        "tdd/tests.md": b"tests bytes",
    }


class TestPinnedConstantsAndPlan(unittest.TestCase):
    """Slice 1: Test pinned constants, planning, and schema validation."""

    def test_pinned_constants(self):
        self.assertEqual(import_upstream.PINNED_TAG, "v1.3.2")
        self.assertEqual(
            import_upstream.PINNED_COMMIT,
            "d1478fcb140db0b93c0c8df17bcfd311844749d0",
        )
        self.assertEqual(
            import_upstream.PINNED_REPO,
            "https://github.com/mattpocock/skills.git",
        )
        self.assertEqual(len(import_upstream.PINNED_SKILLS), 7)
        expected_skills = {
            "code-review",
            "codebase-design",
            "diagnosing-bugs",
            "domain-modeling",
            "grilling",
            "research",
            "tdd",
        }
        self.assertEqual(set(import_upstream.PINNED_SKILLS), expected_skills)

    def test_source_file_map_excludes_openai_yaml(self):
        """openai.yaml metadata must never be mapped or included."""
        for src, dest in import_upstream.SOURCE_FILE_MAP.items():
            self.assertFalse(src.endswith("openai.yaml"))
            self.assertFalse(dest.endswith("openai.yaml"))
        self.assertEqual(len(import_upstream.SOURCE_FILE_MAP), 15)

    def test_plan_import_pure(self):
        """plan_import returns exactly the planned destination map without openai.yaml."""
        synthetic_source = {}
        for src in import_upstream.SOURCE_FILE_MAP:
            synthetic_source[src] = f"content for {src}".encode("utf-8")
        # Add an adversarial openai.yaml to source
        synthetic_source["skills/engineering/tdd/agents/openai.yaml"] = b"metadata: bad"

        planned = import_upstream.plan_import(synthetic_source)
        self.assertEqual(len(planned), 15)
        for dest in planned:
            self.assertNotIn("openai.yaml", dest)
        self.assertIn("LICENSE", planned)
        self.assertIn("tdd/SKILL.md", planned)
        self.assertIn("tdd/mocking.md", planned)
        self.assertIn("tdd/tests.md", planned)

    def test_plan_import_missing_source_file_raises(self):
        """Missing an expected upstream file raises ValueError."""
        incomplete_source = {"LICENSE": b"MIT"}
        with self.assertRaises(ValueError):
            import_upstream.plan_import(incomplete_source)

    def test_build_provenance_and_validation(self):
        """build_provenance produces a document matching canonical schemas."""
        synthetic_files = _make_synthetic_files()
        prov = import_upstream.build_provenance(
            synthetic_files,
            repo=import_upstream.PINNED_REPO,
            tag=import_upstream.PINNED_TAG,
            commit=import_upstream.PINNED_COMMIT,
        )
        self.assertEqual(prov["skill_count"], 7)
        self.assertEqual(prov["file_count"], 15)
        self.assertEqual(prov["tag"], "v1.3.2")
        self.assertEqual(prov["commit"], "d1478fcb140db0b93c0c8df17bcfd311844749d0")

        errs = import_upstream.validate_provenance(prov)
        self.assertEqual(errs, [])


class TestHostDiscoveryBoundary(unittest.TestCase):
    """Slice 2 (Seam 2): Verify that no bundled skill sits on any path scanned by the 4 hosts."""

    def test_destination_path_outside_host_scan_paths(self):
        """references/upstream-skills is outside all host discovery roots."""
        dest_prefix = "references/upstream-skills"

        # Host discovery paths across Claude Code, Antigravity, Codex, OpenCode
        scanned_prefixes = [
            "skills/",
            ".claude-plugin/",
            ".claude/skills/",
            "runtimes/codex/skill/",
            "runtimes/opencode/skill/",
            "runtimes/antigravity/skill/",
            ".opencode/skills/",
            "dist/",
        ]
        for prefix in scanned_prefixes:
            self.assertFalse(
                dest_prefix.startswith(prefix),
                f"Destination {dest_prefix} collides with scanned host prefix {prefix}",
            )

    def test_antigravity_bundle_carries_upstream_skills_only_as_internal_references(self):
        """hostbundle.build for Antigravity carries the pinned tree only at its repo path (B10d, #54).

        Until B10d the bundle carried no upstream file at all; it now carries
        exactly the verified tree, at ``references/upstream-skills/`` (outside the
        host's ``skills/`` scan), and still never as a top-level skill.
        """
        profile_path = _REPO_ROOT / "references" / "host-profiles" / "antigravity.json"
        profile = hostbundle.load_profile(profile_path)
        emitted_files = hostbundle.build(_REPO_ROOT, profile)
        prefix = "references/upstream-skills/"
        carried = {p[len(prefix):]: b for p, b in emitted_files.items() if p.startswith(prefix)}
        tree = _REPO_ROOT / "references" / "upstream-skills"
        self.assertEqual(import_upstream.verify_upstream(tree), [])
        expected = {p.relative_to(tree).as_posix(): p.read_bytes() for p in tree.rglob("*") if p.is_file()}
        self.assertEqual(carried, expected)
        # The committed bundle copy passes the same verifier `make check-upstream-skills` runs.
        self.assertEqual(import_upstream.verify_upstream(
            _REPO_ROOT / "dist" / "antigravity" / "references" / "upstream-skills"), [])

        for path in emitted_files:
            if not path.startswith(prefix):
                self.assertNotIn("upstream-skills", path)
            for skill in import_upstream.PINNED_SKILLS:
                # Upstream skills must not be emitted as an Antigravity top-level skill
                self.assertFalse(
                    path.startswith(f"skills/{skill}/"),
                    f"Antigravity bundle leaked upstream skill {skill}: {path}",
                )

    def test_no_pinned_upstream_skill_is_a_host_discoverable_skill(self):
        """No pinned upstream name is a skill directory any host discovers (B9, #48).

        Before B9 Atlas shipped its own ``grilling`` override, so this exempted it;
        with the overrides removed every pinned name must be absent, without exception.
        """
        self.assertIn("grilling", import_upstream.PINNED_SKILLS)
        for root in ("skills", "runtimes/codex/skill", "runtimes/opencode/skill",
                     "runtimes/antigravity/skill", "dist/antigravity/skills"):
            dirs = {p.name for p in (_REPO_ROOT / root).iterdir() if p.is_dir()}
            self.assertTrue(dirs, root)
            for skill in import_upstream.PINNED_SKILLS:
                self.assertNotIn(skill, dirs, root)


class TestVerifyUpstream(unittest.TestCase):
    """Slice 3 (Seam 1): Verify mode and drift detection."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp_dir.name)

        # Create valid synthetic tree
        self.synthetic_files = _make_synthetic_files()
        for rel, data in self.synthetic_files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

        self.prov = import_upstream.build_provenance(
            self.synthetic_files,
            repo=import_upstream.PINNED_REPO,
            tag=import_upstream.PINNED_TAG,
            commit=import_upstream.PINNED_COMMIT,
        )
        (self.root / "provenance.json").write_text(
            json.dumps(self.prov, indent=2), encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_verify_intact(self):
        """Intact tree yields no mismatches."""
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertEqual(mismatches, [])

    def test_verify_missing_file(self):
        """Deleting a required file is detected as missing file."""
        (self.root / "tdd" / "SKILL.md").unlink()
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("missing file: tdd/SKILL.md" in m for m in mismatches))

    def test_verify_hash_drift(self):
        """Modifying one byte without changing length is detected as hash drift."""
        p = self.root / "LICENSE"
        p.write_bytes(b"xit license bytes")
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("hash drift: LICENSE" in m for m in mismatches))

    def test_verify_byte_size_drift(self):
        """Changing file length is detected as byte-size drift and hash drift."""
        p = self.root / "grilling" / "SKILL.md"
        p.write_bytes(b"grilling bytes appended extra")
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("byte-size drift: grilling/SKILL.md" in m for m in mismatches))

    def test_verify_extra_file(self):
        """An unrecorded file in a skill directory is detected as an extra file."""
        (self.root / "tdd" / "stowaway.txt").write_bytes(b"stowaway")
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("extra file: tdd/stowaway.txt" in m for m in mismatches))

    def test_verify_forbidden_openai_yaml(self):
        """Placing openai.yaml in any skill directory is explicitly rejected."""
        (self.root / "tdd" / "openai.yaml").write_bytes(b"metadata")
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("openai.yaml" in m for m in mismatches))

    def test_verify_extra_package_dir(self):
        """An unrecorded subdirectory is detected as an extra package directory."""
        extra_dir = self.root / "extra-skill"
        extra_dir.mkdir()
        (extra_dir / "SKILL.md").write_bytes(b"extra")
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("extra package dir: extra-skill" in m for m in mismatches))

    def test_verify_tag_or_commit_mismatch(self):
        """Provenance with mismatched tag or commit fails verification."""
        bad_prov = dict(self.prov)
        bad_prov["tag"] = "v1.4.0"
        (self.root / "provenance.json").write_text(
            json.dumps(bad_prov, indent=2), encoding="utf-8"
        )
        mismatches = import_upstream.verify_upstream(self.root)
        self.assertTrue(any("tag mismatch" in m for m in mismatches))

    def test_main_cli_verify_intact_and_drift(self):
        """main(['--verify']) exits 0 when intact and 1 on drift."""
        # Intact
        rc = import_upstream.main(["--verify", "--tree", str(self.root)])
        self.assertEqual(rc, 0)

        # --out alias
        rc = import_upstream.main(["--verify", "--out", str(self.root)])
        self.assertEqual(rc, 0)

        # Drift
        (self.root / "LICENSE").write_bytes(b"tampered")
        rc = import_upstream.main(["--verify", "--tree", str(self.root)])
        self.assertEqual(rc, 1)

    def test_extract_from_git_repo_tag_and_commit(self):
        """extract_from_git_repo validates both tag and commit SHA against local source."""
        source = import_upstream.find_default_source_repo()
        if not source:
            self.skipTest("No local mattpocock/skills clone found")
        if not _clone_has_commit(source):
            self.skipTest(f"the local mattpocock/skills clone at {source} cannot resolve the "
                          f"pinned commit {import_upstream.PINNED_COMMIT} (tag "
                          f"{import_upstream.PINNED_TAG}); fetch that tag into it to run this test")
        files = import_upstream.extract_from_git_repo(
            source, commit=import_upstream.PINNED_COMMIT, tag=import_upstream.PINNED_TAG
        )
        self.assertEqual(len(files), 15)
        self.assertIn("LICENSE", files)

        # Mismatched tag must raise ValueError
        with self.assertRaises(ValueError):
            import_upstream.extract_from_git_repo(
                source, commit=import_upstream.PINNED_COMMIT, tag="v1.0.0"
            )


class TestLocalCloneGate(unittest.TestCase):
    """The clone-dependent extraction test skips, with its reason, on a clone that lacks
    the pin, and runs the extraction on one that has it. Only temporary repositories are
    used: no real clone is written, and the searched locations are not changed -- the
    clone is pointed at through ``ATLAS_UPSTREAM_SKILLS_REPO``, the first one searched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name, "skills")
        self.repo.mkdir()
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "HOME": tmp.name}
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t",
               "-c", "commit.gpgsign=false"]
        run = dict(check=True, capture_output=True, env=dict(os.environ, **env))
        subprocess.run([*git, "init", "-q"], **run)
        (self.repo / "LICENSE").write_text("mit\n", encoding="utf-8")
        subprocess.run([*git, "add", "LICENSE"], **run)
        subprocess.run([*git, "commit", "-q", "-m", "not the pin"], **run)
        self.head = subprocess.run([*git, "rev-parse", "HEAD"], text=True,
                                   **run).stdout.strip()

    def _extraction_test(self):
        return TestVerifyUpstream("test_extract_from_git_repo_tag_and_commit")

    def test_the_check_reads_the_object_store_only(self):
        self.assertTrue(_clone_has_commit(self.repo, self.head))
        self.assertFalse(_clone_has_commit(self.repo))                  # the pin is absent
        self.assertFalse(_clone_has_commit(self.repo.parent))           # not a repository

    def test_a_clone_without_the_pin_skips_with_a_reason(self):
        with mock.patch.dict(os.environ, {"ATLAS_UPSTREAM_SKILLS_REPO": str(self.repo)}):
            self.assertEqual(import_upstream.find_default_source_repo(), self.repo)
            with mock.patch.object(import_upstream, "extract_from_git_repo",
                                   side_effect=AssertionError("extraction ran")):
                with self.assertRaises(unittest.SkipTest) as ctx:
                    self._extraction_test().test_extract_from_git_repo_tag_and_commit()
        reason = str(ctx.exception)
        self.assertIn("cannot resolve the pinned commit %s" % import_upstream.PINNED_COMMIT, reason)
        self.assertIn(str(self.repo), reason)

    def test_a_clone_with_the_pin_runs_the_extraction(self):
        calls = []

        def extract(source, commit, tag):
            calls.append((source, commit, tag))
            if tag != import_upstream.PINNED_TAG:
                raise ValueError("tag mismatch")
            return {"LICENSE": b"x", **{f"f{i}": b"" for i in range(14)}}

        with mock.patch.dict(os.environ, {"ATLAS_UPSTREAM_SKILLS_REPO": str(self.repo)}), \
                mock.patch(__name__ + "._clone_has_commit", return_value=True), \
                mock.patch.object(import_upstream, "extract_from_git_repo", side_effect=extract):
            self._extraction_test().test_extract_from_git_repo_tag_and_commit()
        self.assertEqual(calls, [(self.repo, import_upstream.PINNED_COMMIT, import_upstream.PINNED_TAG),
                                 (self.repo, import_upstream.PINNED_COMMIT, "v1.0.0")])


class TestCommittedTree(unittest.TestCase):
    """Slice 4: Invariant tests against the committed references/upstream-skills tree."""

    @classmethod
    def setUpClass(cls):
        cls.tree = _REPO_ROOT / "references" / "upstream-skills"

    def test_committed_tree_exists_and_verifies(self):
        """The committed tree exists and passes verify_upstream with 0 mismatches."""
        self.assertTrue(self.tree.is_dir(), f"Missing directory: {self.tree}")
        mismatches = import_upstream.verify_upstream(self.tree)
        self.assertEqual(mismatches, [])

    def test_committed_license_present_and_mit(self):
        """Upstream LICENSE is present and carries Matt Pocock copyright."""
        license_path = self.tree / "LICENSE"
        self.assertTrue(license_path.is_file())
        text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", text)
        self.assertIn("Copyright (c) 2026 Matt Pocock", text)

    def test_committed_tree_excludes_openai_yaml(self):
        """No openai.yaml exists anywhere under references/upstream-skills."""
        for path in self.tree.rglob("*"):
            self.assertFalse(path.name == "openai.yaml", f"Found forbidden file: {path}")

    def test_committed_tree_skill_dirs(self):
        """Exactly the 7 expected skill directories exist under references/upstream-skills."""
        subdirs = sorted([d.name for d in self.tree.iterdir() if d.is_dir()])
        self.assertEqual(subdirs, sorted(import_upstream.PINNED_SKILLS))


if __name__ == "__main__":
    unittest.main()
