"""Tests for B7 (#46): Receipt-proven pruning for Codex and OpenCode installs.

Acceptance criteria:
- An upgrade fixture from v4.10.0 removes only proven-owned entries; user skills,
  settings and a separately installed upstream plugin are byte-identical.
- A copied directory with one edited file, or a same-named upstream skill, is kept.
- Missing and suspicious receipt fixtures remove nothing and fail the prune step
  with a listed reason.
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

from scripts import atlasctl


class _PruningFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.repo = self.base / "upstream"
        self.repo.mkdir()

        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")

        # Initial commit: v4.10.0 with 5 skills and 1 catalogue package
        for runtime in ("codex", "opencode"):
            for skill in ("atlas", "atlas-weave", "atlas-resume", "grill-me", "grilling"):
                p = self.repo / "runtimes" / runtime / "skill" / skill / "SKILL.md"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"v4.10.0 {skill}")
        cat = self.repo / "runtimes" / "opencode" / "catalogue" / "academic-paper-reviewer" / "SKILL.md"
        cat.parent.mkdir(parents=True, exist_ok=True)
        cat.write_text("v4.10.0 academic-paper-reviewer")
        (self.repo / "runtimes" / "opencode" / "catalogue" / ".atlas-catalogue.json").write_text(
            json.dumps({"package_count": 1, "expanded_skill_count": 1})
        )
        (self.repo / "runtimes" / "codex" / "catalogue" / ".atlas-catalogue.json").parent.mkdir(parents=True, exist_ok=True)
        (self.repo / "runtimes" / "codex" / "catalogue" / ".atlas-catalogue.json").write_text(
            json.dumps({"package_count": 0, "expanded_skill_count": 0})
        )
        (self.repo / "references").mkdir(exist_ok=True)
        (self.repo / "references" / "skill-registry.json").write_text(
            json.dumps({"skills": [{"name": "academic-paper-reviewer"}]})
        )
        agent = self.repo / "runtimes" / "opencode" / "agent" / "elite-coder.md"
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_text("role")

        for rel, text in (
            ("scripts/__init__.py", ""),
            ("scripts/verdict.py", "# fixture gate\n"),
            (".claude-plugin/plugin.json", json.dumps({"name": "atlas-orchestrator"})),
        ):
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

        self.v410_sha = self.commit("v4.10.0 initial")
        self.git("tag", "v4.10.0")

        self.checkout = pathlib.Path(atlasctl.paths(self.home)["checkout"])
        self.repo_patch = mock.patch.object(atlasctl, "REPO", str(self.repo))
        self.repo_patch.start()
        self.addCleanup(self.repo_patch.stop)

        self.commands = []
        self.host_patch = mock.patch.object(
            atlasctl, "_host_run", side_effect=lambda args, home: self.commands.append(args)
        )
        self.host_patch.start()
        self.addCleanup(self.host_patch.stop)

        self.output_patch = mock.patch.object(
            atlasctl, "_host_output", side_effect=AssertionError("real host query")
        )
        self.output_patch.start()
        self.addCleanup(self.output_patch.stop)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.DEVNULL
        ).strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")


class TestCatalogueCountsDropped(_PruningFixture):
    def test_catalogue_with_arbitrary_count_is_accepted_without_error(self):
        # Add another package without matching hard-coded 116/153
        cat2 = self.repo / "runtimes" / "opencode" / "catalogue" / "pkg-two" / "SKILL.md"
        cat2.parent.mkdir(parents=True, exist_ok=True)
        cat2.write_text("second package")
        (self.repo / "runtimes" / "opencode" / "catalogue" / ".atlas-catalogue.json").write_text(
            json.dumps({"package_count": 2, "expanded_skill_count": 2})
        )
        self.commit("two packages")
        plan = atlasctl.plan(self.home, "main")
        self.assertEqual(plan["catalogue"]["state"], "verified")
        self.assertEqual(plan["catalogue"]["package_roots"], 2)


class TestUpgradeFixtureV410LinkInstall(_PruningFixture):
    def setUp(self):
        super().setUp()
        # Install v4.10.0 via atlasctl
        atlasctl.apply(self.home, "v4.10.0", hosts=("codex", "opencode"))
        # Add user files in codex and opencode
        self.user_codex_skill = self.home / ".codex" / "skills" / "user-custom"
        self.user_codex_skill.mkdir(parents=True)
        (self.user_codex_skill / "SKILL.md").write_text("my custom codex skill")
        self.user_codex_config = self.home / ".codex" / "config.toml"
        self.user_codex_config.write_text("my_setting = true\n")

        self.user_opencode_skill = self.home / ".config" / "opencode" / "skills" / "user-custom"
        self.user_opencode_skill.mkdir(parents=True)
        (self.user_opencode_skill / "SKILL.md").write_text("my custom opencode skill")
        self.user_opencode_settings = self.home / ".config" / "opencode" / "opencode.json"
        self.user_opencode_settings.write_text('{"user": true}\n')

        self.upstream_plugin = self.home / ".config" / "opencode" / "plugins" / "upstream-skills"
        self.upstream_plugin.mkdir(parents=True)
        (self.upstream_plugin / "package.json").write_text('{"name": "upstream-skills"}\n')

        # Snapshot user files
        self.user_files_before = {
            self.user_codex_skill / "SKILL.md": (self.user_codex_skill / "SKILL.md").read_bytes(),
            self.user_codex_config: self.user_codex_config.read_bytes(),
            self.user_opencode_skill / "SKILL.md": (self.user_opencode_skill / "SKILL.md").read_bytes(),
            self.user_opencode_settings: self.user_opencode_settings.read_bytes(),
            self.upstream_plugin / "package.json": (self.upstream_plugin / "package.json").read_bytes(),
        }

        # Create new target release: removes grill-me, grilling, and catalogue from repo
        for runtime in ("codex", "opencode"):
            for s in ("grill-me", "grilling"):
                target = self.repo / "runtimes" / runtime / "skill" / s
                if target.exists():
                    subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(target)], check=True)
        cat_dir = self.repo / "runtimes" / "opencode" / "catalogue"
        subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(cat_dir)], check=True)
        self.new_target_sha = self.commit("upgrade: drop grill-me, grilling and catalogue")

    def test_upgrade_from_v410_removes_proven_owned_entries_and_preserves_user_files(self):
        # Before upgrade: codex has grill-me and grilling links; opencode has academic-paper-reviewer link
        self.assertTrue((self.home / ".codex" / "skills" / "grill-me").is_symlink())
        self.assertTrue((self.home / ".codex" / "skills" / "grilling").is_symlink())
        self.assertTrue((self.home / ".config" / "opencode" / "skills" / "academic-paper-reviewer").is_symlink())

        result = atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))

        # Proven owned entries are removed
        self.assertFalse((self.home / ".codex" / "skills" / "grill-me").exists())
        self.assertFalse((self.home / ".codex" / "skills" / "grilling").exists())
        self.assertFalse((self.home / ".config" / "opencode" / "skills" / "academic-paper-reviewer").exists())

        # Shipped entries remain installed
        self.assertTrue((self.home / ".codex" / "skills" / "atlas").is_symlink())
        self.assertTrue((self.home / ".config" / "opencode" / "skills" / "atlas").is_symlink())

        # User skills, settings, and separately installed upstream plugin are byte-identical
        for path, expected_bytes in self.user_files_before.items():
            self.assertTrue(path.exists(), f"User file missing: {path}")
            self.assertEqual(path.read_bytes(), expected_bytes, f"User file mutated: {path}")

        # Removed entries moved into recorded backup
        prune_record = result.get("prune", {})
        self.assertTrue(prune_record.get("backup"))
        backup_dir = pathlib.Path(prune_record["backup"])
        self.assertTrue(backup_dir.is_dir())
        self.assertTrue((backup_dir / "grill-me").is_symlink())
        self.assertTrue((backup_dir / "grilling").is_symlink())
        self.assertTrue((backup_dir / "academic-paper-reviewer").is_symlink())

    def test_upgrade_and_rollback_restores_pruned_links_and_allows_reapply(self):
        # Apply upgrade
        atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        self.assertFalse((self.home / ".codex" / "skills" / "grill-me").exists())
        self.assertFalse((self.home / ".config" / "opencode" / "skills" / "academic-paper-reviewer").exists())

        # Rollback
        rollback_state = atlasctl.rollback(self.home)
        self.assertEqual(rollback_state["current"], self.v410_sha)

        # Restored links exist and are symlinks
        self.assertTrue((self.home / ".codex" / "skills" / "grill-me").is_symlink())
        self.assertTrue((self.home / ".codex" / "skills" / "grilling").is_symlink())
        self.assertTrue((self.home / ".config" / "opencode" / "skills" / "academic-paper-reviewer").is_symlink())

        # User files still byte-identical
        for path, expected_bytes in self.user_files_before.items():
            self.assertTrue(path.exists(), f"User file missing: {path}")
            self.assertEqual(path.read_bytes(), expected_bytes, f"User file mutated: {path}")

        # Re-apply succeeds and prunes them again
        reapply_result = atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        self.assertEqual(reapply_result["current"], self.new_target_sha)
        self.assertFalse((self.home / ".codex" / "skills" / "grill-me").exists())
        self.assertFalse((self.home / ".config" / "opencode" / "skills" / "academic-paper-reviewer").exists())


class TestUpgradeFixtureCopyInstall(_PruningFixture):
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "clone", str(self.repo), str(self.checkout)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(self.checkout), "checkout", "--detach", "v4.10.0"], check=True, stderr=subprocess.DEVNULL)

        # Seed an OpenCode copy installation with opencode-install.json
        self.opencode_root = self.home / ".config" / "opencode"
        self.skills_root = self.opencode_root / "skills"
        self.cat_skill_dir = self.skills_root / "academic-paper-reviewer"
        self.cat_skill_dir.mkdir(parents=True)
        cat_file = self.cat_skill_dir / "SKILL.md"
        cat_file.write_text("# Academic Paper Reviewer\n")
        cat_hash = hashlib.sha256(cat_file.read_bytes()).hexdigest()

        # User files
        self.user_skill = self.skills_root / "user-custom"
        self.user_skill.mkdir(parents=True)
        (self.user_skill / "SKILL.md").write_text("my custom opencode skill")
        self.user_settings = self.opencode_root / "opencode.json"
        self.user_settings.write_text('{"user": true}\n')
        self.upstream_plugin = self.opencode_root / "plugins" / "upstream-skills"
        self.upstream_plugin.mkdir(parents=True)
        (self.upstream_plugin / "package.json").write_text('{"name": "upstream-skills"}\n')

        self.user_files_before = {
            self.user_skill / "SKILL.md": (self.user_skill / "SKILL.md").read_bytes(),
            self.user_settings: self.user_settings.read_bytes(),
            self.upstream_plugin / "package.json": (self.upstream_plugin / "package.json").read_bytes(),
        }

        # Write opencode-install.json
        self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "opencode-install.json"
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt_data = {
            "schema": 1,
            "name": "atlas-orchestrator-opencode-copy",
            "installed_at": "2026-11-06T12:57:55.963883+00:00",
            "source": {
                "checkout": str(self.checkout),
                "revision": self.v410_sha,
                "describe": "v4.10.0",
                "dirty": False,
            },
            "config_root": str(self.opencode_root),
            "skills_root": str(self.skills_root),
            "agents_root": str(self.opencode_root / "agents"),
            "skills": [
                {"id": "academic-paper-reviewer", "path": str(self.cat_skill_dir), "kind": "catalogue"},
            ],
            "agents": [],
            "files": [
                {
                    "path": str(cat_file),
                    "sha256": cat_hash,
                    "size": len(cat_file.read_bytes()),
                }
            ],
        }
        self.receipt.write_text(json.dumps(self.receipt_data))

        # Target repo drops grill-me, grilling and catalogue
        for runtime in ("codex", "opencode"):
            for s in ("grill-me", "grilling"):
                target = self.repo / "runtimes" / runtime / "skill" / s
                if target.exists():
                    subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(target)], check=True)
        cat_dir = self.repo / "runtimes" / "opencode" / "catalogue"
        subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(cat_dir)], check=True)
        self.commit("upgrade: drop grill-me, grilling and catalogue")

    def test_upgrade_from_copy_install_prunes_copied_directory_and_preserves_user_files(self):
        self.assertTrue(self.cat_skill_dir.is_dir())
        result = atlasctl.apply(self.home, "main", hosts=("opencode",))

        # Proven owned copied directory is removed into backup
        self.assertFalse(self.cat_skill_dir.exists())

        # User files byte-identical
        for path, expected_bytes in self.user_files_before.items():
            self.assertTrue(path.exists(), f"User file missing: {path}")
            self.assertEqual(path.read_bytes(), expected_bytes, f"User file mutated: {path}")

        prune_record = result.get("prune", {})
        self.assertTrue(prune_record.get("backup"))
        backup_dir = pathlib.Path(prune_record["backup"])
        self.assertTrue((backup_dir / "academic-paper-reviewer").is_dir())
        self.assertEqual(
            (backup_dir / "academic-paper-reviewer" / "SKILL.md").read_text(),
            "# Academic Paper Reviewer\n",
        )

    def test_upgrade_and_rollback_restores_copied_directory_and_allows_reapply(self):
        result = atlasctl.apply(self.home, "main", hosts=("opencode",))
        self.assertFalse(self.cat_skill_dir.exists())

        # Rollback
        rollback_state = atlasctl.rollback(self.home)
        self.assertEqual(rollback_state["current"], self.v410_sha)

        # Restored copied directory is a physical directory
        self.assertTrue(self.cat_skill_dir.is_dir())
        self.assertFalse(self.cat_skill_dir.is_symlink())
        self.assertEqual(
            (self.cat_skill_dir / "SKILL.md").read_text(),
            "# Academic Paper Reviewer\n",
        )

        # Not claimed in state["links"]
        self.assertNotIn(str(self.cat_skill_dir), rollback_state.get("links", []))

        # User files byte-identical
        for path, expected_bytes in self.user_files_before.items():
            self.assertTrue(path.exists(), f"User file missing: {path}")
            self.assertEqual(path.read_bytes(), expected_bytes, f"User file mutated: {path}")

        # Re-apply succeeds and prunes it again
        reapply_result = atlasctl.apply(self.home, "main", hosts=("opencode",))
        self.assertFalse(self.cat_skill_dir.exists())


class TestCopiedDirectoryEditedOrUpstreamPreserved(_PruningFixture):
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "clone", str(self.repo), str(self.checkout)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(self.checkout), "checkout", "--detach", "v4.10.0"], check=True, stderr=subprocess.DEVNULL)

        self.opencode_root = self.home / ".config" / "opencode"
        self.skills_root = self.opencode_root / "skills"
        self.cat_skill_dir = self.skills_root / "academic-paper-reviewer"
        self.cat_skill_dir.mkdir(parents=True)
        cat_file = self.cat_skill_dir / "SKILL.md"
        cat_file.write_text("# Original Academic Paper Reviewer\n")
        original_hash = hashlib.sha256(cat_file.read_bytes()).hexdigest()

        # Same-named upstream skill
        self.upstream_grilling = self.skills_root / "grilling"
        self.upstream_grilling.mkdir(parents=True)
        (self.upstream_grilling / "SKILL.md").write_text("# Upstream Matt Pocock Grilling\n")

        self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "opencode-install.json"
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt_data = {
            "schema": 1,
            "name": "atlas-orchestrator-opencode-copy",
            "installed_at": "2026-11-06T12:57:55.963883+00:00",
            "source": {
                "checkout": str(self.checkout),
                "revision": self.v410_sha,
                "describe": "v4.10.0",
                "dirty": False,
            },
            "config_root": str(self.opencode_root),
            "skills_root": str(self.skills_root),
            "agents_root": str(self.opencode_root / "agents"),
            "skills": [
                {"id": "academic-paper-reviewer", "path": str(self.cat_skill_dir), "kind": "catalogue"},
            ],
            "agents": [],
            "files": [
                {
                    "path": str(cat_file),
                    "sha256": original_hash,
                    "size": len(cat_file.read_bytes()),
                }
            ],
        }
        self.receipt.write_text(json.dumps(self.receipt_data))

        # User edits one file in academic-paper-reviewer
        cat_file.write_text("# Modified by user\n")

        # Target repo drops grill-me, grilling and catalogue
        for runtime in ("codex", "opencode"):
            for s in ("grill-me", "grilling"):
                target = self.repo / "runtimes" / runtime / "skill" / s
                if target.exists():
                    subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(target)], check=True)
        cat_dir = self.repo / "runtimes" / "opencode" / "catalogue"
        subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(cat_dir)], check=True)
        self.commit("upgrade: drop grill-me, grilling and catalogue")

    def test_copied_directory_with_edited_file_and_same_named_upstream_skill_are_kept(self):
        result = atlasctl.apply(self.home, "main", hosts=("opencode",))

        # Both the edited copied directory and the same-named upstream skill are KEPT
        self.assertTrue(self.cat_skill_dir.is_dir())
        self.assertEqual(
            (self.cat_skill_dir / "SKILL.md").read_text(),
            "# Modified by user\n",
        )
        self.assertTrue(self.upstream_grilling.is_dir())
        self.assertEqual(
            (self.upstream_grilling / "SKILL.md").read_text(),
            "# Upstream Matt Pocock Grilling\n",
        )

        prune_record = result.get("prune", {})
        self.assertNotIn(str(self.cat_skill_dir), prune_record.get("removed", []))
        self.assertNotIn(str(self.upstream_grilling), prune_record.get("removed", []))


class TestMissingAndSuspiciousReceipts(_PruningFixture):
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "clone", str(self.repo), str(self.checkout)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(self.checkout), "checkout", "--detach", "v4.10.0"], check=True, stderr=subprocess.DEVNULL)

        self.opencode_root = self.home / ".config" / "opencode"
        self.skills_root = self.opencode_root / "skills"
        self.cat_skill_dir = self.skills_root / "academic-paper-reviewer"
        self.cat_skill_dir.mkdir(parents=True)
        self.cat_file = self.cat_skill_dir / "SKILL.md"
        self.cat_file.write_text("# Academic Paper Reviewer\n")
        self.cat_hash = hashlib.sha256(self.cat_file.read_bytes()).hexdigest()

        self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "opencode-install.json"
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt_data = {
            "schema": 1,
            "name": "atlas-orchestrator-opencode-copy",
            "installed_at": "2026-11-06T12:57:55.963883+00:00",
            "source": {
                "checkout": str(self.checkout),
                "revision": self.v410_sha,
                "describe": "v4.10.0",
                "dirty": False,
            },
            "config_root": str(self.opencode_root),
            "skills_root": str(self.skills_root),
            "agents_root": str(self.opencode_root / "agents"),
            "skills": [
                {"id": "academic-paper-reviewer", "path": str(self.cat_skill_dir), "kind": "catalogue"},
            ],
            "agents": [],
            "files": [
                {
                    "path": str(self.cat_file),
                    "sha256": self.cat_hash,
                    "size": len(self.cat_file.read_bytes()),
                }
            ],
        }

        # Target repo drops grill-me, grilling and catalogue
        for runtime in ("codex", "opencode"):
            for s in ("grill-me", "grilling"):
                target = self.repo / "runtimes" / runtime / "skill" / s
                if target.exists():
                    subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(target)], check=True)
        cat_dir = self.repo / "runtimes" / "opencode" / "catalogue"
        subprocess.run(["git", "-C", str(self.repo), "rm", "-rf", str(cat_dir)], check=True)
        self.commit("upgrade: drop grill-me, grilling and catalogue")

    def test_missing_receipt_removes_nothing_and_fails_prune_step_with_exit_unowned(self):
        # Do not write self.receipt (missing receipt)
        with mock.patch("sys.stderr.write") as stderr_mock:
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        # Exit code must be EXIT_UNOWNED (3)
        self.assertEqual(code, 3)
        # Directory must NOT be removed
        self.assertTrue(self.cat_skill_dir.exists())
        # Stderr mentions not proven Atlas-owned / missing receipt
        err_output = "".join(call.args[0] for call in stderr_mock.call_args_list)
        self.assertIn("not proven Atlas-owned", err_output)
        self.assertIn("missing receipt", err_output)

    def test_suspicious_receipt_invalid_schema_removes_nothing_and_fails(self):
        self.receipt.write_text("{not json")
        with mock.patch("sys.stderr.write") as stderr_mock:
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        self.assertEqual(code, 3)
        self.assertTrue(self.cat_skill_dir.exists())
        err_output = "".join(call.args[0] for call in stderr_mock.call_args_list)
        self.assertIn("suspicious receipt: invalid schema", err_output)

    def test_suspicious_receipt_path_outside_host_roots_removes_nothing_and_fails(self):
        data = dict(self.receipt_data)
        data["files"] = [{"path": str(self.home / "other" / "file.txt"), "sha256": "0" * 64, "size": 0}]
        self.receipt.write_text(json.dumps(data))
        with mock.patch("sys.stderr.write") as stderr_mock:
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        self.assertEqual(code, 3)
        self.assertTrue(self.cat_skill_dir.exists())
        err_output = "".join(call.args[0] for call in stderr_mock.call_args_list)
        self.assertIn("outside host roots", err_output)

    def test_suspicious_receipt_hash_mismatch_removes_nothing_and_fails(self):
        # Forge receipt with mismatched revision
        data = dict(self.receipt_data)
        data["source"] = dict(data["source"], revision="0" * 40)
        self.receipt.write_text(json.dumps(data))
        with mock.patch("sys.stderr.write") as stderr_mock:
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        self.assertEqual(code, 3)
        self.assertTrue(self.cat_skill_dir.exists())
        err_output = "".join(call.args[0] for call in stderr_mock.call_args_list)
        self.assertIn("hash mismatch", err_output)


class TestInterruptedApplyReconcile(_PruningFixture):
    def test_reconcile_restores_pruned_entries_after_interrupted_apply(self):
        # Set up an installed v4.10.0
        subprocess.run(["git", "clone", str(self.repo), str(self.checkout)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "-C", str(self.checkout), "checkout", "--detach", "v4.10.0"], check=True, stderr=subprocess.DEVNULL)
        state_path = self.home / ".local" / "share" / "atlas-orchestrator" / "install.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        backup_dir = self.home / ".local" / "share" / "atlas-orchestrator" / "backups" / "prune-test"
        backup_dir.mkdir(parents=True, exist_ok=True)

        target_file = self.home / ".config" / "opencode" / "skills" / "pruned-skill" / "SKILL.md"
        backup_skill = backup_dir / "pruned-skill"
        backup_skill.mkdir(parents=True, exist_ok=True)
        (backup_skill / "SKILL.md").write_text("# Pruned Skill Content\n")

        manifest_file = backup_dir / "manifest.json"
        manifest_file.write_text(json.dumps({
            "removals": [{
                "original": str(target_file.parent),
                "backup": str(backup_skill),
                "is_symlink": False,
            }]
        }))

        # Target file does not exist yet (it was pruned to backup)
        self.assertFalse(target_file.exists())

        # Write an "installing" journal with the prune record
        pre_backup = self.home / ".local" / "share" / "atlas-orchestrator" / "backups" / "pre-install.json"
        pre_backup.write_text(json.dumps({
            "status": "installed",
            "current": self.v410_sha,
            "checkout": str(self.checkout),
            "links": [],
        }))

        state_path.write_text(json.dumps({
            "status": "installing",
            "current": self.v410_sha,
            "previous": self.v410_sha,
            "checkout": str(self.checkout),
            "backup": str(pre_backup),
            "prune": {
                "backup": str(backup_dir),
                "removed": [str(target_file.parent)],
            },
        }))

        # Run _reconcile
        recovered = atlasctl._reconcile(self.home)
        self.assertIsNotNone(recovered)

        # Pruned skill directory must be restored!
        self.assertTrue(target_file.is_file())
        self.assertEqual(target_file.read_text(), "# Pruned Skill Content\n")


class TestCatalogueValidationCountsMismatch(_PruningFixture):
    def test_catalogue_validation_rejects_count_mismatch(self):
        subprocess.run(["git", "clone", str(self.repo), str(self.checkout)], check=True, stdout=subprocess.DEVNULL)
        cat_meta = self.checkout / "runtimes" / "opencode" / "catalogue" / ".atlas-catalogue.json"
        cat_meta.write_text(json.dumps({"package_count": 999, "expanded_skill_count": 999}))
        with self.assertRaises(ValueError) as ctx:
            atlasctl._validate_catalogue(self.checkout)
        self.assertIn("incomplete opencode catalogue", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
