"""A10 (#38): atlasctl migrates the managed Antigravity symlink to a NATIVE install.

Real local Git and a temporary HOME; a FAKE `agy` executable first on PATH records
its argv and simulates `plugin install/uninstall/list --json` inside that HOME the way
agy 1.5.2 was measured to behave (2026-11-07, isolated HOME): `list` does not report
a symlinked plugin, `install` refuses a symlinked destination and otherwise replaces
the destination with a byte copy of the bundle. The real `~/.gemini` and the real
`agy` are never touched — except by the opt-in live class at the bottom, which runs
only with `ATLAS_LIVE_AGY=1` and an isolated `ATLAS_LIVE_AGY_HOME`.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import atlasctl

_FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
home = Path(os.environ["HOME"])
with open(os.environ["FAKE_AGY_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "home": str(home)}) + "\n")
plugins = home / ".gemini" / "config" / "plugins"
manifest = home / ".gemini" / "config" / "import_manifest.json"
fail = os.environ.get("FAKE_AGY_FAIL", "")
args = sys.argv[1:]
if args[:1] != ["plugin"]:
    sys.exit(2)
def imports():
    try:
        return json.loads(manifest.read_text()).get("imports") or []
    except (OSError, ValueError):
        return []
def save(entries):
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"imports": entries or None}, indent=2))
if args[1] == "list":
    out = []
    for entry in sorted(plugins.iterdir()) if plugins.is_dir() else []:
        meta = entry / ".antigravity-plugin" / "plugin.json"
        if entry.is_symlink() or not meta.is_file():
            continue
        value = json.loads(meta.read_text())
        out.append({"name": value["name"], "enabled": True, "version": value.get("version"),
                    "source": "antigravity", "path": str(entry)})
    print(json.dumps(out, indent=2))
elif args[1] == "install":
    if fail == "install":
        print("Error: simulated install failure", file=sys.stderr); sys.exit(1)
    source = Path(args[2])
    if not source.is_dir():
        print("Error: install target must be a directory", file=sys.stderr); sys.exit(1)
    name = json.loads((source / ".antigravity-plugin" / "plugin.json").read_text())["name"]
    dest = plugins / name
    if dest.is_symlink():
        print("Error: refusing symlinked destination: %s" % dest, file=sys.stderr); sys.exit(1)
    if dest.exists():
        shutil.rmtree(dest)
    plugins.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, symlinks=True)
    save([e for e in imports() if e.get("name") != name] + [{"name": name, "source": "antigravity"}])
    print("Installed to %s" % dest)
elif args[1] == "uninstall":
    dest = plugins / args[2]
    if dest.is_dir() and not dest.is_symlink():
        shutil.rmtree(dest)
    save([e for e in imports() if e.get("name") != args[2]])
    print('Uninstalled plugin "%s"' % args[2])
else:
    sys.exit(2)
'''


def _tree_digest(root: Path) -> str:
    """Byte-level digest of a tree: relative path, kind, link target or content."""
    digest = hashlib.sha256()
    if not root.exists() and not root.is_symlink():
        return "absent"
    paths = [root] + sorted(root.rglob("*")) if root.is_dir() and not root.is_symlink() else [root]
    for path in paths:
        rel = str(path.relative_to(root.parent))
        if path.is_symlink():
            digest.update(b"L" + rel.encode() + b"\0" + os.readlink(path).encode() + b"\0")
        elif path.is_dir():
            digest.update(b"D" + rel.encode() + b"\0")
        else:
            digest.update(b"F" + rel.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class _AgyFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.repo = self.base / "upstream"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        for rel, text in (("scripts/__init__.py", ""), ("scripts/verdict.py", "# fixture gate\n"),
                          (".claude-plugin/plugin.json", json.dumps({"name": "atlas-orchestrator"})),
                          ("runtimes/codex/skill/atlas/SKILL.md", "fixture")):
            self.write(rel, text)
        for skill in atlasctl.SKILLS:  # rollback re-validates every host's links
            for runtime in ("codex", "opencode"):
                self.write("runtimes/%s/skill/%s/SKILL.md" % (runtime, skill), "fixture")
        self.v490 = self.commit("v4.9.0-style tree, no Antigravity bundle")
        self.checkout = Path(atlasctl.paths(self.home)["checkout"])
        self.dest = self.home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"
        self.state = Path(atlasctl.paths(self.home)["state"])
        self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "plugin-roots.json"
        bindir = self.base / "bin"
        bindir.mkdir()
        agy = bindir / "agy"
        agy.write_text(_FAKE_AGY)
        agy.chmod(0o755)
        self.log = self.base / "agy.log"
        self.log.write_text("")
        env = mock.patch.dict(os.environ, {"PATH": str(bindir) + os.pathsep + os.environ["PATH"],
                                           "FAKE_AGY_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        repo = mock.patch.object(atlasctl, "REPO", str(self.repo))
        repo.start()
        self.addCleanup(repo.stop)
        # Only the agy CLI is executed for real (the fake); other host CLIs are recorded.
        real = atlasctl._host_run
        self.other_commands: list[list[str]] = []

        def host_run(args, home):
            if args[0] == "agy":
                return real(args, home)
            self.other_commands.append(args)
        hr = mock.patch.object(atlasctl, "_host_run", side_effect=host_run)
        hr.start()
        self.addCleanup(hr.stop)
        self.assertEqual(shutil.which("agy"), str(agy))

    # -- helpers -----------------------------------------------------------
    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def add_bundle(self, version="4.10.0", marker="one"):
        for rel, text in (
                (".antigravity-plugin/plugin.json", json.dumps({"name": "atlas-orchestrator",
                                                                 "version": version})),
                ("scripts/__init__.py", ""), ("scripts/verdict.py", "# bundled gate %s\n" % marker),
                ("skills/atlas/SKILL.md", "bundle %s" % marker)):
            self.write("dist/antigravity/" + rel, text)
        return self.commit("antigravity bundle " + marker)

    def agy_calls(self):
        return [json.loads(line)["argv"] for line in self.log.read_text().splitlines()]

    def v490_install(self):
        """Reproduce a v4.9.0 managed install: checkout, receipt, bare symlink."""
        atlasctl.apply(self.home, "main", hosts=("codex",))
        self.dest.parent.mkdir(parents=True, exist_ok=True)
        self.dest.symlink_to(self.checkout, target_is_directory=True)
        state = json.loads(self.state.read_text())
        state["links"] = state["links"] + [str(self.dest)]
        self.state.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
        self.other_commands.clear()

    def seed_user_state(self):
        """Another plugin, a user-linked plugin, and Antigravity settings Atlas does not own."""
        other = self.home / ".gemini" / "config" / "plugins" / "other-plugin"
        (other / ".antigravity-plugin").mkdir(parents=True)
        (other / ".antigravity-plugin" / "plugin.json").write_text('{"name": "other-plugin"}')
        (other / "skills" / "x" / "SKILL.md").parent.mkdir(parents=True)
        (other / "skills" / "x" / "SKILL.md").write_text("user skill")
        mine = self.base / "my-plugin"
        mine.mkdir()
        (self.home / ".gemini" / "config" / "plugins" / "linked-plugin").symlink_to(mine)
        (self.home / ".gemini" / "config" / "config.json").write_text('{"theme": "mine",\n "x": 1}\n')
        (self.home / ".gemini" / "settings.json").write_text('{"user": true}\n')

    def foreign_digests(self):
        cfg = self.home / ".gemini"
        return {str(p): _tree_digest(p) for p in [
            cfg / "config" / "plugins" / "other-plugin", cfg / "config" / "plugins" / "linked-plugin",
            cfg / "config" / "config.json", cfg / "settings.json"]}

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = atlasctl.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class TestUpgradeFromManagedSymlink(_AgyFixture):
    def test_upgrade_installs_natively_and_backs_up_the_proven_symlink(self):
        self.v490_install()
        self.seed_user_state()
        foreign = self.foreign_digests()
        new = self.add_bundle()
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(result["current"], new)
        # Native: a real directory agy lists, byte-identical to the bundle.
        self.assertFalse(self.dest.is_symlink())
        self.assertTrue(self.dest.is_dir())
        self.assertEqual(_tree_digest(self.dest).__class__, str)
        self.assertEqual(
            sorted(p.relative_to(self.dest) for p in self.dest.rglob("*")),
            sorted(p.relative_to(self.checkout / "dist" / "antigravity")
                   for p in (self.checkout / "dist" / "antigravity").rglob("*")))
        self.assertIn(["plugin", "install", str(self.checkout / "dist" / "antigravity")],
                      self.agy_calls())
        # The old symlink was MOVED into a recorded backup, never deleted.
        record = result["antigravity"]
        self.assertEqual(record["previous"]["kind"], "symlink")
        backup = Path(record["previous"]["backup"])
        self.assertTrue(backup.is_symlink())
        self.assertEqual(backup.resolve(), self.checkout.resolve())
        self.assertTrue(str(backup).startswith(atlasctl.paths(self.home)["backups"]))
        self.assertEqual(record["unowned"], [])
        # The receipt names the installed copy agy reports.
        self.assertEqual(json.loads(self.receipt.read_text())["antigravity"], str(self.dest.resolve()))
        # Nothing Atlas does not own changed.
        self.assertEqual(foreign, self.foreign_digests())
        self.assertEqual(json.loads(self.state.read_text())["antigravity"], record)

    def test_plan_shows_the_owned_symlink_migration(self):
        self.v490_install()
        self.add_bundle()
        before = _tree_digest(self.home)
        plan = atlasctl.plan(self.home, "main", hosts=("antigravity",))
        native = plan["hosts"]["antigravity"]["native"]
        self.assertEqual(native["action"], "migrate-symlink")
        self.assertEqual(native["owned"], [str(self.dest)])
        self.assertEqual(native["unowned"], [])
        self.assertEqual(native["command"], ["agy", "plugin", "install",
                                             str(self.checkout / "dist" / "antigravity")])
        self.assertEqual(before, _tree_digest(self.home))
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()])

    def test_a_ref_without_a_bundle_refuses_antigravity_and_moves_nothing(self):
        self.v490_install()
        before = _tree_digest(self.dest)
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertNotEqual(code, 0)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(before, _tree_digest(self.dest))


class TestRollbackAndIdempotence(_AgyFixture):
    def test_rollback_restores_the_symlink_and_unregisters_the_native_install(self):
        self.v490_install()
        self.seed_user_state()
        foreign = self.foreign_digests()
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({"opencode": str(self.checkout)}))
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("antigravity", json.loads(self.receipt.read_text()))
        state = atlasctl.rollback(self.home)
        self.assertEqual(state["current"], self.v490)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        self.assertIn(["plugin", "uninstall", "atlas-orchestrator"], self.agy_calls())
        # The receipt is back to its pre-migration content: no antigravity entry,
        # the other host's entry untouched.
        self.assertEqual(json.loads(self.receipt.read_text()), {"opencode": str(self.checkout)})
        self.assertEqual(foreign, self.foreign_digests())
        # The restored link is listed again, so a later apply can prove it once more.
        self.assertIn(str(self.dest), json.loads(self.state.read_text())["links"])
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertFalse(self.dest.is_symlink())

    def test_second_apply_changes_nothing(self):
        self.v490_install()
        self.seed_user_state()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        gemini = _tree_digest(self.home / ".gemini")
        roots = self.receipt.read_bytes()
        backups = sorted(Path(atlasctl.paths(self.home)["backups"]).iterdir())
        calls = len(self.agy_calls())
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(result["antigravity"]["action"], "unchanged")
        self.assertEqual(gemini, _tree_digest(self.home / ".gemini"))
        self.assertEqual(roots, self.receipt.read_bytes())
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()[calls:]])
        # No new Antigravity backup (the install.json backup is the pre-existing behaviour).
        new = [p for p in sorted(Path(atlasctl.paths(self.home)["backups"]).iterdir())
               if p not in backups]
        self.assertFalse([p for p in new if "antigravity" in p.name])

    def test_native_upgrade_rollback_reinstalls_the_previous_native_copy(self):
        self.v490_install()
        self.add_bundle(version="4.10.0", marker="one")
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        first = _tree_digest(self.dest)
        self.add_bundle(version="4.11.0", marker="two")
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(result["antigravity"]["previous"]["kind"], "native")
        self.assertNotEqual(first, _tree_digest(self.dest))
        atlasctl.rollback(self.home)
        self.assertEqual(first, _tree_digest(self.dest))
        self.assertFalse(self.dest.is_symlink())
        self.assertEqual(json.loads(self.receipt.read_text())["antigravity"], str(self.dest.resolve()))

    def test_a_failed_native_install_restores_the_symlink(self):
        self.v490_install()
        self.add_bundle()
        state_before = self.state.read_bytes()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install"}):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        self.assertEqual(state_before, self.state.read_bytes())


class TestUnownedPaths(_AgyFixture):
    def assert_refused(self, kind="unowned"):
        self.add_bundle()
        before = _tree_digest(self.dest)
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity", "codex")
        self.assertNotEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["antigravity"][kind], [str(self.dest)])
        self.assertEqual(before, _tree_digest(self.dest))
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()])
        # Non-conflicting installation proceeded.
        self.assertEqual(result["status"], "installed")
        self.assertTrue((self.home / ".codex" / "skills" / "atlas").is_symlink())
        self.assertIn(str(self.dest), err)
        plan = atlasctl.plan(self.home, "main", hosts=("antigravity",))
        self.assertEqual(plan["hosts"]["antigravity"]["native"][kind], [str(self.dest)])
        return result

    def test_missing_receipt(self):
        self.v490_install()
        self.state.rename(self.base / "lost-install.json")
        self.assert_refused()

    def test_suspicious_receipt_bad_schema(self):
        self.v490_install()
        state = json.loads(self.state.read_text())
        state["links"] = {"not": "a list"}
        self.state.write_text(json.dumps(state))
        result = self.assert_refused()
        self.assertIn("invalid schema", result["antigravity"]["reasons"][str(self.dest)])

    def test_suspicious_receipt_hash_mismatch(self):
        self.v490_install()
        state = json.loads(self.state.read_text())
        state["current"] = "0" * 40
        self.state.write_text(json.dumps(state))
        result = self.assert_refused()
        self.assertIn("hash mismatch", result["antigravity"]["reasons"][str(self.dest)])

    def test_suspicious_receipt_path_outside_host_roots(self):
        self.v490_install()
        state = json.loads(self.state.read_text())
        state["links"].append(str(self.base / "elsewhere" / "atlas"))
        self.state.write_text(json.dumps(state))
        result = self.assert_refused()
        self.assertIn("outside host roots", result["antigravity"]["reasons"][str(self.dest)])

    def test_unlisted_symlink(self):
        self.v490_install()
        state = json.loads(self.state.read_text())
        state["links"] = [link for link in state["links"] if link != str(self.dest)]
        self.state.write_text(json.dumps(state))
        self.assert_refused()

    def test_user_owned_file_at_the_destination_is_refused(self):
        atlasctl.apply(self.home, "main", hosts=("codex",))
        self.dest.parent.mkdir(parents=True)
        self.dest.write_text("my own file")
        self.assert_refused(kind="conflicts")
        self.assertEqual(self.dest.read_text(), "my own file")

    def test_user_owned_directory_agy_does_not_list_is_refused(self):
        atlasctl.apply(self.home, "main", hosts=("codex",))
        (self.dest / "notes").mkdir(parents=True)
        (self.dest / "notes" / "keep.md").write_text("mine")
        self.assert_refused(kind="conflicts")

    def test_unowned_symlink_with_no_bundle_change_exit_nonzero(self):
        self.v490_install()
        self.state.unlink()
        self.add_bundle()
        code, _, _ = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                   "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 3)
        self.assertTrue(self.dest.is_symlink())


class TestNoRm(_AgyFixture):
    _DELETERS = ("unlink", "rmtree", "remove", "rmdir", "removedirs")

    def test_migrate_and_rollback_delete_nothing_under_the_host_or_backups(self):
        self.v490_install()
        self.seed_user_state()
        self.add_bundle()
        deleted: list[str] = []
        guarded = (str(self.home / ".gemini"), atlasctl.paths(self.home)["backups"])

        def wrap(original):
            def call(path, *args, **kwargs):
                target = os.fspath(path)
                if (os.path.lexists(target)
                        and any(os.path.abspath(target).startswith(g) for g in guarded)):
                    deleted.append(target)
                return original(path, *args, **kwargs)
            return call
        patches = [mock.patch.object(os, "unlink", wrap(os.unlink)),
                   mock.patch.object(os, "remove", wrap(os.remove)),
                   mock.patch.object(os, "rmdir", wrap(os.rmdir)),
                   mock.patch.object(shutil, "rmtree", wrap(shutil.rmtree))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        atlasctl.rollback(self.home)
        self.assertEqual(deleted, [])

    def test_antigravity_code_paths_contain_no_deleting_call(self):
        tree = ast.parse(Path(atlasctl.__file__).read_text(encoding="utf-8"))
        functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                     and ("agy" in node.name or "antigravity" in node.name)]
        self.assertGreaterEqual(len(functions), 4)
        for function in functions:
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    self.assertNotIn(name, self._DELETERS, function.name)
                if isinstance(node, ast.Constant) and node.value == "rm":
                    self.fail("%s spells an rm command" % function.name)


@unittest.skipUnless(os.environ.get("ATLAS_LIVE_AGY") == "1",
                     "LIVE agy NOT RUN: set ATLAS_LIVE_AGY=1 and ATLAS_LIVE_AGY_HOME=<empty dir> "
                     "to run the real agy against an isolated HOME")
class TestLiveAgy(unittest.TestCase):
    """Opt-in: the REAL agy, an isolated HOME, the tracked dist/antigravity bundle."""

    def setUp(self):
        home = os.environ.get("ATLAS_LIVE_AGY_HOME", "")
        if not home or not os.path.isabs(home):
            self.skipTest("LIVE agy NOT RUN: ATLAS_LIVE_AGY_HOME must be an absolute isolated HOME")
        self.home = Path(home)
        import pwd
        real = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        if self.home.resolve() in (real, Path(os.path.expanduser("~")).resolve()):
            self.skipTest("LIVE agy NOT RUN: refusing the real home directory")
        if shutil.which("agy") is None:
            self.skipTest("LIVE agy NOT RUN: agy is not on PATH")
        sys.stderr.write("\nLIVE agy RUN against isolated HOME %s\n" % self.home)

    def test_symlink_is_invisible_then_native_install_is_listed(self):
        bundle = Path(__file__).resolve().parents[1] / "dist" / "antigravity"
        dest = self.home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"
        self.assertFalse(dest.exists() or dest.is_symlink(), "isolated HOME must start empty")
        managed = self.home / "managed"
        (managed / ".claude-plugin").mkdir(parents=True)
        dest.parent.mkdir(parents=True)
        dest.symlink_to(managed, target_is_directory=True)
        listed = json.loads(atlasctl._host_output(["agy", "plugin", "list", "--json"], self.home) or "[]")
        self.assertNotIn("atlas-orchestrator", [entry.get("name") for entry in listed])
        with self.assertRaises(subprocess.CalledProcessError):
            atlasctl._host_run(["agy", "plugin", "install", str(bundle)], self.home)
        moved = self.home / "backup-link"
        os.rename(dest, moved)
        atlasctl._host_run(["agy", "plugin", "install", str(bundle)], self.home)
        entry = atlasctl._agy_entry(self.home)
        self.assertEqual(entry["path"], str(dest))
        self.assertEqual(sorted(entry["skills"]), ["atlas", "atlas-resume", "atlas-weave"])
        self.assertEqual(len(entry["agents"]), 7)
        atlasctl._host_run(["agy", "plugin", "uninstall", "atlas-orchestrator"], self.home)
        os.rename(moved, dest)
        self.assertTrue(dest.is_symlink())


if __name__ == "__main__":
    unittest.main()
