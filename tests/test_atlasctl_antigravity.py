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

from scripts import atlasctl, pluginroot

_ROOT = Path(__file__).resolve().parents[1]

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
        path = "/elsewhere/" + entry.name if fail == "list-elsewhere" else str(entry)
        out.append({"name": value["name"], "enabled": True, "version": value.get("version"),
                    "source": "antigravity", "path": path})
    print(json.dumps(out, indent=2))
elif args[1] == "install":
    if fail == "install":
        print("Error: simulated install failure", file=sys.stderr); sys.exit(1)
    once = home / ".fake-agy-failed-once"
    if fail == "install-partial-once" and not once.exists():
        once.write_text("x")
        fail = "install-partial"
    if fail == "install-partial":
        partial = plugins / "atlas-orchestrator"
        if not partial.is_symlink():
            (partial / "skills").mkdir(parents=True, exist_ok=True)
            (partial / "skills" / "half-copied.md").write_text("partial")
        print("Error: simulated failure after a partial copy", file=sys.stderr); sys.exit(1)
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
    if fail == "install-garbled":
        (dest / "garbled.txt").write_text("not what the source held")
    save([e for e in imports() if e.get("name") != name] + [{"name": name, "source": "antigravity"}])
    print("Installed to %s" % dest)
elif args[1] == "uninstall":
    if os.environ.get("FAKE_AGY_UNINSTALL_FAIL"):
        print("Error: simulated uninstall failure", file=sys.stderr); sys.exit(1)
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

    def v490_install(self, applies=2):
        """Produce the v4.9.0 managed install by RUNNING the v4.9.0 atlasctl.

        The released code is read from the `v4.9.0` tag and executed in a child
        `python3 -I` against the temporary home. ``applies=2`` is the common real
        state (an install that was updated once): v4.9.0 recorded in ``links`` only
        the links one apply CREATED, so its second apply drops the Antigravity link.
        """
        shown = subprocess.run(["git", "-C", str(_ROOT), "show", "v4.9.0:scripts/atlasctl.py"],
                               capture_output=True, text=True)
        if shown.returncode != 0:
            message = "v4.9.0 tag unavailable (shallow clone?): %s" % shown.stderr.strip()
            if os.environ.get("CI"):
                self.fail(message)
            self.skipTest("NOT RUN: " + message)
        old = self.base / "v490" / "atlasctl.py"
        old.parent.mkdir(exist_ok=True)
        old.write_text(shown.stdout)
        for number in range(applies):
            if number:
                self.write("CHANGES.txt", "v4.9.0-era update %d for %s\n" % (number, self.home.name))
                self.commit("v4.9.0-era update %d" % number)
            subprocess.run([sys.executable, "-I", str(old), "apply", "--home", str(self.home),
                            "--repo", str(self.repo), "--ref", "main", "--hosts", "antigravity"],
                           check=True, capture_output=True, text=True, cwd=str(self.base))
        self.v490_head = self.git("rev-parse", "HEAD")
        # Pin the population (rule 2.5): this IS the v4.9.0 state under test.
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        state = json.loads(self.state.read_text())
        self.assertNotIn("receipt_format", state)
        self.assertEqual(str(self.dest) in state["links"], applies == 1)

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
        self.assertEqual(state["current"], self.v490_head)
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
        receipt = self.state.read_bytes()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        # Nothing to do, so nothing is written: no receipt, no backup, no agy install.
        self.assertEqual(gemini, _tree_digest(self.home / ".gemini"))
        self.assertEqual(roots, self.receipt.read_bytes())
        self.assertEqual(receipt, self.state.read_bytes())
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()[calls:]])
        self.assertEqual(backups, sorted(Path(atlasctl.paths(self.home)["backups"]).iterdir()))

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
        # plan shows it first (read-only). After apply the other hosts write a fresh,
        # valid receipt, which may legitimately prove the fixed destination later.
        plan = atlasctl.plan(self.home, "main", hosts=("antigravity",))
        self.assertEqual(plan["hosts"]["antigravity"]["native"][kind], [str(self.dest)])
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity", "opencode")
        self.assertNotEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["antigravity"][kind], [str(self.dest)])
        self.assertEqual(before, _tree_digest(self.dest))
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()])
        # Non-conflicting installation proceeded.
        self.assertEqual(result["status"], "installed")
        self.assertTrue((self.home / ".config" / "opencode" / "skills" / "atlas").is_symlink())
        self.assertIn(str(self.dest), err)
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

    def test_a_receipt_written_by_this_version_still_proves_the_fixed_destination(self):
        # Orchestrator decision (round 3): the fixed-destination anchor is offered for
        # ANY fully valid receipt; `receipt_format` is data only. An unlisted link at
        # any OTHER spelling stays unowned (tests/test_ownership.py).
        self.v490_install()
        # OpenCode, not Codex: since the B10 fix a Codex-only apply at an unchanged
        # revision links nothing and is a no-op that keeps the v4.9.0 receipt.
        atlasctl.apply(self.home, "main", hosts=("opencode",))
        self.assertIn("receipt_format", json.loads(self.state.read_text()))
        self.assertNotIn(str(self.dest), json.loads(self.state.read_text())["links"])
        native = atlasctl._antigravity_preflight(self.home)
        self.assertEqual(native["action"], "migrate-symlink")
        self.assertIn("legacy fixed destination", native["reasons"][str(self.dest)])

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


class TestLegacyReceipts(_AgyFixture):
    """B1: both real v4.9.0 receipt shapes migrate, and the anchor used is recorded."""

    def migrate(self):
        self.add_bundle()
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertFalse(self.dest.is_symlink())
        self.assertTrue(Path(result["antigravity"]["previous"]["backup"]).is_symlink())
        return result["antigravity"]["reasons"][str(self.dest)]

    def test_an_install_updated_once_migrates_by_the_legacy_anchor(self):
        self.v490_install(applies=2)
        self.assertIn("legacy fixed destination", self.migrate())

    def test_a_single_apply_receipt_migrates_by_its_links(self):
        self.v490_install(applies=1)
        self.assertIn("receipt links", self.migrate())

    def cli(self, *hosts):
        args = ["apply", "--home", str(self.home), "--ref", "main", "--repo", str(self.repo)]
        return self.run_main(*(args + (["--hosts", *hosts] if hosts else [])))

    def test_b1b_v490_twice_then_codex_then_antigravity(self):
        self.v490_install(applies=2)
        self.assertEqual(self.cli("codex")[0], 0)
        self.add_bundle()
        code, out, err = self.cli("antigravity")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.dest.is_symlink())
        self.assertIn("legacy fixed destination", json.loads(out)["antigravity"]["reasons"][str(self.dest)])

    def test_b1c_v490_twice_then_plain_apply_then_antigravity(self):
        self.v490_install(applies=2)
        self.assertEqual(self.cli()[0], 0)  # default hosts: claude codex opencode
        self.add_bundle()
        code, out, err = self.cli("antigravity")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.dest.is_symlink())


class TestJournalAndRestore(_AgyFixture):
    def test_m3_the_backup_is_journalled_before_the_symlink_moves(self):
        self.v490_install()
        self.add_bundle()
        with mock.patch.object(atlasctl.os, "rename", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):  # a kill between journal and move
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        journal = json.loads(self.state.read_text())
        self.assertEqual(journal["status"], "installing")
        backup = journal["antigravity"]["previous"]["backup"]
        self.assertTrue(backup.startswith(atlasctl.paths(self.home)["backups"]))
        self.assertTrue(self.dest.is_symlink())

    def partial_failure(self, uninstall_fails):
        self.v490_install()
        self.add_bundle()
        receipt_before = json.loads(self.state.read_text())
        env = {"FAKE_AGY_FAIL": "install-partial"}
        if uninstall_fails:
            env["FAKE_AGY_UNINSTALL_FAIL"] = "1"
        with mock.patch.dict(os.environ, env):
            code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                           "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 2)
        self.assertIn("moved aside (not deleted)", err)
        self.assertNotIn("Traceback", err)
        # The symlink is back, the partial copy was moved aside -- not deleted.
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        journal = json.loads(self.state.read_text())
        # NEW-1: the kept receipt is the pre-apply one -- valid, current == HEAD.
        self.assertEqual({k: v for k, v in journal.items() if k != "antigravity_recovery"},
                         receipt_before)
        self.assertEqual(journal["current"], self.head())
        recovery = journal["antigravity_recovery"]
        self.assertTrue(recovery["resolved"])
        aside = [Path(p) for p in recovery["set_aside"]]
        self.assertEqual(len(aside), 1)
        self.assertEqual((aside[0] / "skills" / "half-copied.md").read_text(), "partial")
        self.assertTrue(str(aside[0]).startswith(atlasctl.paths(self.home)["backups"]))
        self.assertTrue(recovery["previous"]["backup"])
        return recovery

    def head(self):
        return subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"],
                                       text=True).strip()

    def test_m1_partial_copy_and_failed_uninstall_still_restore_the_symlink(self):
        recovery = self.partial_failure(uninstall_fails=True)
        self.assertTrue(recovery["warnings"])

    def test_a_set_aside_alone_keeps_the_journal(self):
        # Standards 3: uninstall succeeds; only the set-aside happened, and it is recorded.
        recovery = self.partial_failure(uninstall_fails=False)
        self.assertFalse(recovery.get("warnings"))

    def test_new1_a_reapply_after_a_kept_journal_completes(self):
        self.partial_failure(uninstall_fails=True)
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.dest.is_symlink())
        # A resolved record is pruned once a later apply succeeds; the copy of the
        # receipt in the backups keeps it.
        state = json.loads(self.state.read_text())
        self.assertNotIn("antigravity_recovery", state)
        kept = json.loads(Path(state["backup"]).read_text())
        self.assertTrue(kept["antigravity_recovery"]["set_aside"])

    def incomplete_restore(self):
        """The put-back move itself fails: the symlink stays in the backup."""
        self.v490_install()
        self.add_bundle()
        real_move = atlasctl._move

        def failing_put_back(source, destination):
            if Path(destination) == self.dest:
                raise OSError("simulated: cannot put the link back")
            return real_move(source, destination)
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-partial"}), \
                mock.patch.object(atlasctl, "_move", failing_put_back):
            code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                           "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 2)
        self.assertIn("INCOMPLETE", err)
        self.assertIn("cannot put the link back", err)  # the restore error, not the install's
        self.assertFalse(self.dest.exists() or self.dest.is_symlink())
        journal = json.loads(self.state.read_text())
        self.assertFalse(journal["antigravity_recovery"]["resolved"])
        self.assertEqual(journal["current"], self.head())  # NEW-1
        self.assertEqual(journal["status"], "installed")
        return journal

    def test_new1_an_incomplete_restore_is_finished_by_the_next_apply(self):
        self.incomplete_restore()
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.dest.is_symlink())
        self.assertTrue(self.dest.is_dir())
        state = json.loads(self.state.read_text())
        self.assertNotIn("antigravity_recovery", state)  # pruned after success
        self.assertTrue(json.loads(Path(state["backup"]).read_text())["antigravity_recovery"]["resolved"])

    def test_new2_rollback_twice_after_an_incomplete_restore(self):
        journal = self.incomplete_restore()
        failed = self.git("rev-parse", "HEAD")  # the revision the failed apply tried
        heads = {journal["current"], journal["previous"]}
        for _ in range(2):
            set_aside_before = sorted(Path(atlasctl.paths(self.home)["backups"]).glob("*set-aside*"))
            atlasctl.rollback(self.home)
            self.assertTrue(self.dest.is_symlink())
            self.assertEqual(self.dest.resolve(), self.checkout.resolve())
            # No second set-aside of the correctly restored link.
            self.assertEqual(set_aside_before,
                             sorted(Path(atlasctl.paths(self.home)["backups"]).glob("*set-aside*")))
            self.assertIn(self.head(), heads)
            self.assertNotEqual(self.head(), failed)

    def test_new2_a_failed_rollback_returns_git_to_where_it_was(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        state = json.loads(self.state.read_text())
        state["current"] = state["previous"]  # a journal that disagrees with HEAD
        self.state.write_text(json.dumps(state))
        head = self.head()
        backup = Path(state["antigravity"]["previous"]["backup"])
        backup.rename(self.base / "lost-backup")  # forces the Antigravity restore to fail
        with self.assertRaises(atlasctl.AntigravityRestoreError):
            atlasctl.rollback(self.home)
        self.assertEqual(self.head(), head)

    def test_new3_crash_after_install_then_rollback_restores(self):
        self.v490_install()
        self.add_bundle()
        def killed(*args, **kwargs):  # SIGKILL right after agy copied the bundle
            raise KeyboardInterrupt
        with mock.patch.object(atlasctl, "_agy_entry", killed):
            with self.assertRaises(KeyboardInterrupt):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertTrue(self.dest.is_dir() and not self.dest.is_symlink())  # native copy
        self.assertEqual(json.loads(self.state.read_text())["status"], "installing")
        state = atlasctl.rollback(self.home)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        self.assertEqual(self.head(), self.v490_head)  # the pre-migration revision
        aside = [Path(p) for p in state["antigravity_recovery"]["set_aside"]]
        self.assertTrue((aside[0] / ".antigravity-plugin" / "plugin.json").is_file())

    def test_new4_a_missing_backup_refuses_without_uninstalling(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        state = json.loads(self.state.read_text())
        Path(state["antigravity"]["previous"]["backup"]).rename(self.base / "lost-backup")
        calls = len(self.agy_calls())
        native = _tree_digest(self.dest)
        with self.assertRaises(atlasctl.AntigravityRestoreError):
            atlasctl.rollback(self.home)
        self.assertEqual(self.agy_calls()[calls:], [])
        self.assertEqual(native, _tree_digest(self.dest))
        kept = json.loads(self.state.read_text())  # Standards 2: journal kept on failure
        self.assertFalse(kept["antigravity_recovery"]["resolved"])

    def test_record_without_previous_is_a_value_error(self):
        with self.assertRaises(ValueError):
            atlasctl._record_part({"destination": "/x"}, "previous")

    def test_move_refuses_an_existing_destination(self):
        source, target = self.base / "src", self.base / "dst"
        source.write_text("source")
        target.write_text("target")
        with self.assertRaises(ValueError):
            atlasctl._move(source, target)
        self.assertEqual((source.read_text(), target.read_text()), ("source", "target"))
        empty = self.base / "empty-dir"
        empty.mkdir()
        other = self.base / "other-dir"
        other.mkdir()
        with self.assertRaises(ValueError):
            atlasctl._move(other, empty)
        self.assertTrue(other.is_dir() and empty.is_dir())

    def test_a_missing_agy_exits_2_without_a_traceback_and_moves_nothing_for_good(self):
        self.v490_install()
        self.add_bundle()
        empty = self.base / "empty-bin"
        empty.mkdir()
        os.symlink(shutil.which("git"), empty / "git")  # git only; no agy anywhere on PATH
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            self.assertIsNone(shutil.which("agy"))
            code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                           "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 2)
        self.assertIn("required program not found: agy", err)
        self.assertNotIn("Traceback", err)
        self.assertTrue(self.dest.is_symlink())

    def test_a_cross_device_move_is_refused_with_a_clear_message(self):
        self.v490_install()
        self.add_bundle()
        import errno
        with mock.patch.object(atlasctl.os, "rename", side_effect=OSError(errno.EXDEV, "EXDEV")):
            with self.assertRaises(ValueError) as caught:
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("different filesystems", str(caught.exception))
        self.assertTrue(self.dest.is_symlink())

    def test_post_install_report_must_name_the_destination(self):
        # S2(b): agy claiming success but listing the plugin elsewhere is a failure.
        self.v490_install()
        self.add_bundle()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "list-elsewhere"}):
            with self.assertRaises(ValueError) as caught:
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("did not report", str(caught.exception))
        self.assertTrue(self.dest.is_symlink())
        self.assertFalse(self.receipt.exists() and "antigravity" in json.loads(self.receipt.read_text()))


class TestToctou(_AgyFixture):
    """M2: the link moved must be the link proven, however long the apply took."""

    def swap(self):
        os.rename(self.dest, self.base / "aside")
        (self.dest / "notes").mkdir(parents=True)
        (self.dest / "notes" / "mine.md").write_text("user data")

    def assert_user_dir_untouched(self):
        self.assertEqual((self.dest / "notes" / "mine.md").read_text(), "user data")
        self.assertEqual(list(Path(atlasctl.paths(self.home)["backups"]).rglob("mine.md")), [])
        self.assertNotIn(["plugin", "install"], [c[:2] for c in self.agy_calls()])

    def test_a_swap_before_the_move_is_never_moved(self):
        self.v490_install()
        self.add_bundle()
        real_backup, renamed = atlasctl._backup_state, []
        real_rename = os.rename

        def backup_then_swap(*args, **kwargs):
            result = real_backup(*args, **kwargs)
            self.swap()
            return result

        def record(src, dst, *a, **k):
            renamed.append((os.fspath(src), os.fspath(dst)))
            return real_rename(src, dst, *a, **k)
        with mock.patch.object(atlasctl, "_backup_state", backup_then_swap), \
                mock.patch.object(atlasctl.os, "rename", record):
            with self.assertRaises(ValueError) as caught:
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("changed after its ownership was proven", str(caught.exception))
        backups = atlasctl.paths(self.home)["backups"]
        # The pre-move recheck refused it: nothing ever went into the backups.
        self.assertEqual([pair for pair in renamed if pair[1].startswith(backups)], [])
        self.assert_user_dir_untouched()

    def test_a_swap_after_the_recheck_is_put_back(self):
        self.v490_install()
        self.add_bundle()
        real_recheck = atlasctl._antigravity_recheck

        def recheck_then_swap(*args, **kwargs):
            real_recheck(*args, **kwargs)
            self.swap()
        with mock.patch.object(atlasctl, "_antigravity_recheck", recheck_then_swap):
            with self.assertRaises(ValueError) as caught:
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("put back", str(caught.exception))
        self.assert_user_dir_untouched()


class TestGuards(_AgyFixture):
    def test_s2a_symlinked_parent_with_a_real_destination_is_refused(self):
        real = self.base / "real-plugins"
        (real / "atlas-orchestrator" / ".antigravity-plugin").mkdir(parents=True)
        (real / "atlas-orchestrator" / ".antigravity-plugin" / "plugin.json").write_text(
            json.dumps({"name": "atlas-orchestrator"}))
        (self.home / ".gemini" / "config").mkdir(parents=True)
        (self.home / ".gemini" / "config" / "plugins").symlink_to(real, target_is_directory=True)
        native = atlasctl._antigravity_preflight(self.home)
        self.assertEqual(native["conflicts"], [str(self.dest)])
        self.assertEqual(native["reasons"][str(self.dest)], "unowned parent path")

    def test_s2c_an_unchanged_apply_re_registers_a_dropped_root(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        pluginroot.unregister("antigravity", data_home=self.receipt.parent.parent)
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(json.loads(self.receipt.read_text())["antigravity"], str(self.dest.resolve()))

    def prior_root(self):
        prior = self.base / "prior-root"
        (prior / "scripts").mkdir(parents=True)
        (prior / "scripts" / "__init__.py").write_text("")
        (prior / "scripts" / "verdict.py").write_text("")
        (prior / "plugin.json").write_text(json.dumps({"name": "atlas-orchestrator"}))
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        self.receipt.write_text(json.dumps({"antigravity": str(prior)}))
        return prior

    def test_s2d_rollback_restores_a_different_prior_root(self):
        self.v490_install()
        prior = self.prior_root()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(json.loads(self.receipt.read_text())["antigravity"], str(self.dest.resolve()))
        atlasctl.rollback(self.home)
        self.assertEqual(json.loads(self.receipt.read_text())["antigravity"], str(prior.resolve()))

    def test_s2e_a_prior_root_that_no_longer_validates_is_unregistered(self):
        self.v490_install()
        prior = self.prior_root()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        (prior / "scripts" / "verdict.py").rename(prior / "verdict.moved")
        atlasctl.rollback(self.home)
        self.assertNotIn("antigravity", json.loads(self.receipt.read_text()))

    def test_m1_a_recorded_foreign_workspace_link_does_not_poison_the_receipt(self):
        self.v490_install()
        state = json.loads(self.state.read_text())
        state["links"].append(str(self.base / "old-workspace" / ".agents" / "plugins" / "atlas-orchestrator"))
        self.state.write_text(json.dumps(state))
        self.assertEqual(atlasctl._antigravity_preflight(self.home)["action"], "migrate-symlink")
        state["links"].append(str(self.base / "elsewhere" / "stray-link"))
        self.state.write_text(json.dumps(state))
        self.assertIn("outside host roots",
                      atlasctl._antigravity_preflight(self.home)["reasons"][str(self.dest)])

    def test_m2_apply_apply_rollback_still_restores_the_symlink(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        # Not a no-op (opencode links are new), so the unchanged Antigravity record is
        # CARRIED FORWARD with the pre-migration revision.
        second = atlasctl.apply(self.home, "main", hosts=("antigravity", "opencode"))
        self.assertTrue(second["antigravity"]["carried_forward"])
        state = atlasctl.rollback(self.home)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        # The restored link serves the PRE-migration code again, not the new revision.
        head = subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"],
                                       text=True).strip()
        self.assertEqual(head, self.v490_head)
        self.assertEqual(state["current"], self.v490_head)


class TestRollbackHostScope(_AgyFixture):
    """B10 fix, defect 1: an Antigravity-only install rolls back Antigravity alone.

    Before the fix rollback also ran ``claude plugin marketplace add``/``update`` and
    the Codex commands, so on a home without Claude Code it exited 2.
    """

    def test_an_antigravity_only_rollback_runs_no_other_host(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(json.loads(self.state.read_text())["hosts"], ["antigravity"])
        self.other_commands.clear()
        code, out, err = self.run_main("rollback", "--home", str(self.home))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.other_commands, [])
        self.assertTrue(self.dest.is_symlink())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".config" / "opencode").exists())

    def test_the_antigravity_restore_is_gated_on_the_recorded_hosts(self):
        # Review of ec7f968: a receipt whose hosts exclude Antigravity must not have its
        # Antigravity record rolled back (the record alone is not consent).
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        state = json.loads(self.state.read_text())
        state["hosts"] = ["opencode"]
        state["host_commands"] = {"opencode": []}
        self.state.write_text(json.dumps(state))
        digest = _tree_digest(self.dest)
        calls = len(self.agy_calls())
        rolled = atlasctl.rollback(self.home)
        self.assertEqual(len(self.agy_calls()), calls)
        self.assertFalse(self.dest.is_symlink())
        self.assertEqual(_tree_digest(self.dest), digest)
        self.assertNotEqual(rolled["antigravity"]["action"], "rolled-back")

class TestWorkspace(_AgyFixture):
    def test_s3_workspace_link_is_created_and_kept_across_apply_and_rollback(self):
        workspace = self.base / "workspace"
        workspace.mkdir()
        ws_link = workspace / ".agents" / "plugins" / "atlas-orchestrator"
        self.add_bundle()
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",), workspace=workspace)
        self.assertTrue(ws_link.is_symlink())
        self.assertEqual(ws_link.resolve(), self.checkout.resolve())
        self.assertIn(str(ws_link), result["links"])
        self.assertTrue(self.dest.is_dir() and not self.dest.is_symlink())
        self.add_bundle(version="4.11.0", marker="two")
        atlasctl.apply(self.home, "main", hosts=("antigravity",), workspace=workspace)
        atlasctl.rollback(self.home, workspace=workspace)
        self.assertTrue(ws_link.is_symlink())
        self.assertEqual(ws_link.resolve(), self.checkout.resolve())


class TestStandingRefusal(_AgyFixture):
    """NEW-A: a refusal lasts until the user consents with --adopt-antigravity-link."""

    def cli(self, *extra, hosts=("antigravity", "codex")):
        return self.run_main("apply", "--home", str(self.home), "--ref", "main",
                             "--repo", str(self.repo), "--hosts", *hosts, *extra)

    def head(self):
        return subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"],
                                       text=True).strip()

    def refuse_twice_then_adopt(self, spoil):
        self.v490_install()
        spoil()
        self.add_bundle()
        for attempt in range(2):
            code, out, err = self.cli()
            self.assertEqual(code, 3, (attempt, err))
            self.assertTrue(self.dest.is_symlink())
            self.assertEqual(json.loads(self.state.read_text())["antigravity"]["action"], "blocked")
        self.assertIn("--adopt-antigravity-link", err)
        # Another host's apply that REWRITES the receipt (a new revision, so not a
        # no-op) does not wash the refusal out.
        self.write("CHANGES-refusal.txt", "advance %s\n" % self.home.name)
        self.commit("advance past the refusal")
        receipt_before = self.state.read_bytes()
        self.assertEqual(self.cli(hosts=("codex",))[0], 0)
        self.assertNotEqual(receipt_before, self.state.read_bytes())
        self.assertEqual(json.loads(self.state.read_text())["antigravity"]["action"], "blocked")
        self.assertEqual(self.cli()[0], 3)
        pre = self.head()
        code, out, err = self.cli("--adopt-antigravity-link")
        self.assertEqual(code, 0, err)
        record = json.loads(out)["antigravity"]
        self.assertTrue(record["adopted_by_flag"])
        self.assertFalse(self.dest.is_symlink())
        atlasctl.rollback(self.home)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(self.dest.resolve(), self.checkout.resolve())
        self.assertEqual(self.head(), pre)

    def test_missing_receipt(self):
        self.refuse_twice_then_adopt(lambda: self.state.rename(self.base / "lost.json"))

    def edit(self, change):
        def spoil():
            state = json.loads(self.state.read_text())
            change(state)
            self.state.write_text(json.dumps(state))
        return spoil

    def test_hash_mismatch(self):
        self.refuse_twice_then_adopt(self.edit(lambda s: s.update(current="0" * 40)))

    def test_bad_schema(self):
        self.refuse_twice_then_adopt(self.edit(lambda s: s.update(links={"not": "a list"})))

    def test_path_outside_host_roots(self):
        self.refuse_twice_then_adopt(
            self.edit(lambda s: s["links"].append(str(self.base / "elsewhere" / "x"))))

    def test_plan_previews_the_adoption(self):
        self.v490_install()
        self.state.rename(self.base / "lost.json")
        self.add_bundle()
        self.cli()
        self.assertEqual(atlasctl.plan(self.home, "main", hosts=("antigravity",))
                         ["hosts"]["antigravity"]["native"]["action"], "blocked")
        self.assertEqual(atlasctl.plan(self.home, "main", hosts=("antigravity",), adopt=True)
                         ["hosts"]["antigravity"]["native"]["action"], "migrate-symlink")


class TestRecoveryEscape(_AgyFixture):
    def test_newb_abandon_an_unfinishable_restore(self):
        self.v490_install()
        self.add_bundle()
        real_move = atlasctl._move

        def failing_put_back(source, destination):
            if Path(destination) == self.dest:
                raise OSError("simulated: cannot put the link back")
            return real_move(source, destination)
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-partial"}), \
                mock.patch.object(atlasctl, "_move", failing_put_back):
            self.run_main("apply", "--home", str(self.home), "--ref", "main",
                          "--repo", str(self.repo), "--hosts", "antigravity")
        backup = Path(json.loads(self.state.read_text())["antigravity_recovery"]["previous"]["backup"])
        backup.rename(self.base / "really-gone")  # the backup is genuinely lost
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 2)
        self.assertIn("rollback --abandon-antigravity-recovery", err)
        code, out, err = self.run_main("rollback", "--home", str(self.home),
                                       "--abandon-antigravity-recovery")
        self.assertEqual(code, 0, err)
        record = json.loads(self.state.read_text())["antigravity_recovery"]
        self.assertTrue(record["abandoned"])
        self.assertTrue((self.base / "really-gone").is_symlink())  # nothing deleted
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 0, err)

    def test_abandon_with_nothing_pending_is_refused(self):
        self.v490_install()
        code, out, err = self.run_main("rollback", "--home", str(self.home),
                                       "--abandon-antigravity-recovery")
        self.assertEqual(code, 2)
        self.assertIn("nothing to abandon", err)


class TestRestoreKinds(_AgyFixture):
    """Standards round 4: the native and absent restore branches, each pinned."""

    def native_upgrade(self):
        self.v490_install()
        self.add_bundle(version="4.10.0", marker="one")
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        first = _tree_digest(self.dest)
        self.add_bundle(version="4.11.0", marker="two")
        return first

    def test_native_failed_upgrade_already_equal_needs_no_reinstall(self):
        first = self.native_upgrade()
        calls = len(self.agy_calls())
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install"}):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(first, _tree_digest(self.dest))
        installs = [c for c in self.agy_calls()[calls:] if c[:2] == ["plugin", "install"]]
        self.assertEqual(len(installs), 1)  # the failed one; no reinstall of the backup

    def test_native_partial_upgrade_is_reinstalled_from_the_backup(self):
        first = self.native_upgrade()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-partial-once"}):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(first, _tree_digest(self.dest))

    def upgraded(self):
        first = self.native_upgrade()
        result = atlasctl.apply(self.home, "main", hosts=("antigravity",))
        return first, Path(result["antigravity"]["previous"]["backup"])

    def test_a_tampered_native_backup_is_refused_without_change(self):
        _, backup = self.upgraded()
        (backup / "tampered.txt").write_text("x")
        now, calls = _tree_digest(self.dest), len(self.agy_calls())
        with self.assertRaises(atlasctl.AntigravityRestoreError):
            atlasctl.rollback(self.home)
        self.assertEqual(now, _tree_digest(self.dest))
        self.assertEqual(self.agy_calls()[calls:], [])

    def test_a_reinstall_with_a_different_digest_is_an_error(self):
        self.upgraded()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-garbled"}):
            with self.assertRaises(atlasctl.AntigravityRestoreError):
                atlasctl.rollback(self.home)

    def fresh(self):
        atlasctl.apply(self.home, "main", hosts=("codex",))
        self.add_bundle()

    def test_absent_a_failed_fresh_install_leaves_the_destination_absent(self):
        self.fresh()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-partial"}):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertFalse(self.dest.exists() or self.dest.is_symlink())
        aside = json.loads(self.state.read_text())["antigravity_recovery"]["set_aside"]
        self.assertTrue((Path(aside[0]) / "skills" / "half-copied.md").is_file())

    def test_absent_a_rolled_back_fresh_install_is_set_aside(self):
        self.fresh()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        state = atlasctl.rollback(self.home)
        self.assertFalse(self.dest.exists() or self.dest.is_symlink())
        aside = Path(state["antigravity"]["set_aside"][0])
        self.assertTrue((aside / ".antigravity-plugin" / "plugin.json").is_file())

    def test_a_resolved_absent_record_never_sets_aside_a_later_install(self):
        self.fresh()
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        native = _tree_digest(self.dest)
        state = json.loads(self.state.read_text())
        state["antigravity_recovery"] = {"destination": str(self.dest), "resolved": True,
                                         "previous": {"kind": "absent", "backup": None}}
        self.state.write_text(json.dumps(state))
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(native, _tree_digest(self.dest))

    def test_an_unknown_record_kind_raises(self):
        with self.assertRaises(ValueError):
            atlasctl._antigravity_restore(self.home, {"destination": str(self.dest),
                                                      "previous": {"kind": "weird"}})

    def test_load_state_rejects_a_non_object(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("[1, 2]")
        self.assertIsNone(atlasctl._load_state(self.state))
        self.state.write_text("{")
        self.assertIsNone(atlasctl._load_state(self.state))

    def test_recovery_rolls_back_the_root_receipt(self):
        self.v490_install()
        self.add_bundle()
        real, calls = atlasctl._write_json, []

        def third_write_dies(path, value):
            calls.append(path)
            if len(calls) == 3:  # intent, journal, FINAL: killed just before the final one
                raise KeyboardInterrupt
            return real(path, value)
        with mock.patch.object(atlasctl, "_write_json", third_write_dies):
            with self.assertRaises(KeyboardInterrupt):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertIn("antigravity", json.loads(self.receipt.read_text()))
        atlasctl.rollback(self.home)
        self.assertNotIn("antigravity", json.loads(self.receipt.read_text()))
        self.assertTrue(self.dest.is_symlink())

    def test_a_failed_first_install_parks_the_fresh_clone(self):
        self.add_bundle()
        with mock.patch.dict(os.environ, {"FAKE_AGY_FAIL": "install-partial"}):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertFalse(self.checkout.exists())
        journal = json.loads(self.state.read_text())
        self.assertTrue((Path(journal["failed_clone"]) / ".git").is_dir())
        self.assertTrue(journal["failed_clone"].startswith(atlasctl.paths(self.home)["backups"]))
        code, out, err = self.run_main("apply", "--home", str(self.home), "--ref", "main",
                                       "--repo", str(self.repo), "--hosts", "antigravity")
        self.assertEqual(code, 0, err)


_DRIVER = r'''
import os, signal, sys
root, kind, n, when = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
args = sys.argv[sys.argv.index("--") + 1:]
sys.path.insert(0, root)
from scripts import atlasctl
count = {"rename": 0, "agy": 0, "write": 0}
def hit(k):
    count[k] += 1
    return k == kind and count[k] == n
def die():
    os.kill(os.getpid(), signal.SIGKILL)
real_rename = os.rename
def rename(a, b, *x, **y):
    h = hit("rename")
    if h and when == "before": die()
    r = real_rename(a, b, *x, **y)
    if h: die()
    return r
os.rename = rename
real_host = atlasctl._host_run
def host_run(a, home):
    if a[0] != "agy":
        return None  # other host CLIs are not under test
    h = hit("agy")
    if h and when == "before": die()
    r = real_host(a, home)
    if h: die()
    return r
atlasctl._host_run = host_run
real_w = atlasctl._write_json
def write(p, v):
    h = hit("write")
    if h and when == "before": die()
    r = real_w(p, v)
    if h: die()
    return r
atlasctl._write_json = write
sys.exit(atlasctl.main(args))
'''


class TestCrashMatrix(_AgyFixture):
    """NEW-C/NEW-D: SIGKILL at every journal write, rename and agy call of a migration
    and of its rollback; then (a) apply + rollback or (b) rollback must both end
    with the original symlink and the pre-migration HEAD."""

    APPLY_POINTS = [(k, n, w) for k, n in (("write", 1), ("write", 2), ("write", 3),
                                           ("rename", 1), ("agy", 1))
                    for w in ("before", "after")]
    ROLLBACK_POINTS = [(k, n, w) for k, n in (("write", 1), ("write", 2), ("rename", 1),
                                              ("rename", 2), ("agy", 1))
                       for w in ("before", "after")]

    def setUp(self):
        super().setUp()
        self.driver = self.base / "driver.py"
        self.driver.write_text(_DRIVER)
        self.case = 0

    def drive(self, kind, n, when, *args):
        return subprocess.run([sys.executable, str(self.driver), str(_ROOT), kind, str(n), when,
                               "--", *args, "--home", str(self.home)],
                              capture_output=True, text=True, cwd=str(self.base))

    def fresh_case(self):
        self.case += 1
        self.home = self.base / ("home-%d" % self.case)
        self.home.mkdir()
        self.checkout = Path(atlasctl.paths(self.home)["checkout"])
        self.dest = self.home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"
        self.state = Path(atlasctl.paths(self.home)["state"])
        self.v490_install()
        self.add_bundle(marker="case-%d" % self.case)

    def head(self):
        return subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"],
                                       text=True).strip()

    def apply_args(self):
        return ("apply", "--ref", "main", "--repo", str(self.repo), "--hosts", "antigravity")

    def assert_original(self, label):
        self.assertTrue(self.dest.is_symlink(), label)
        self.assertEqual(self.dest.resolve(), self.checkout.resolve(), label)
        self.assertEqual(self.head(), self.v490_head, label)

    def recover(self, mode, label, untouched, completed=False):
        if mode == "a":
            done = self.drive("none", 0, "", *self.apply_args())
            self.assertEqual(done.returncode, 0, (label, done.stderr[-800:]))
            self.assertFalse(self.dest.is_symlink(), label)
        done = self.drive("none", 0, "", "rollback")
        self.assertEqual(done.returncode, 0, (label, done.stderr[-800:]))
        if (untouched or completed) and mode == "b":
            # Killed before any journal (or after the run completed): this
            # rollback undoes the last COMPLETED operation, as documented, so
            # only the link is asserted.
            self.assertTrue(self.dest.is_symlink(), label)
            return
        self.assert_original(label)

    def test_newc_apply_crash_points(self):
        for kind, n, when in self.APPLY_POINTS:
            for mode in ("a", "b"):
                label = "apply %s#%d %s, then %s" % (kind, n, when, mode)
                with self.subTest(label):
                    self.fresh_case()
                    receipt = self.state.read_bytes()
                    crashed = self.drive(kind, n, when, *self.apply_args())
                    self.assertEqual(crashed.returncode, -9, (label, crashed.stderr[-800:]))
                    self.recover(mode, label, untouched=self.state.read_bytes() == receipt)

    def test_newd_rollback_crash_points(self):
        for kind, n, when in self.ROLLBACK_POINTS:
            for mode in ("a", "b"):
                label = "rollback %s#%d %s, then %s" % (kind, n, when, mode)
                with self.subTest(label):
                    self.fresh_case()
                    done = self.drive("none", 0, "", *self.apply_args())
                    self.assertEqual(done.returncode, 0, done.stderr[-800:])
                    crashed = self.drive(kind, n, when, "rollback")
                    self.assertEqual(crashed.returncode, -9, (label, crashed.stderr[-800:]))
                    self.recover(mode, label, untouched=False,
                                 completed=(kind, n, when) == ("write", 2, "after"))


class TestHealthyReRun(_AgyFixture):
    """Owner requirement: re-running never moves a healthy installation.

    After a successful native install, repeated applies (and rollback + apply,
    apply) leave the installed tree's digest, every inode and mtime in it, the
    backups directory, the install receipt and the plugin-root receipt unchanged.
    Run with and without a carried, resolved recovery record.
    """

    ALL = ("claude", "codex", "opencode", "antigravity")

    def install(self):
        self.v490_install()
        self.add_bundle(marker=self.home.name)
        atlasctl.apply(self.home, "main", hosts=self.ALL)
        self.assertFalse(self.dest.is_symlink())

    def add_resolved_record(self):
        state = json.loads(self.state.read_text())
        state["antigravity_recovery"] = {"destination": str(self.dest), "resolved": True,
                                         "previous": {"kind": "absent", "backup": None},
                                         "set_aside": [str(self.base / "earlier-aside")]}
        self.state.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")

    def snapshot(self):
        backups = Path(atlasctl.paths(self.home)["backups"])
        tree = [self.dest] + sorted(self.dest.rglob("*"))
        return {
            "digest": _tree_digest(self.dest),
            "stat": [(str(p), os.lstat(p).st_ino, os.lstat(p).st_mtime_ns) for p in tree],
            "backups": _tree_digest(backups) if backups.exists() else "absent",
            "receipt": self.state.read_bytes(),
            "roots": self.receipt.read_bytes(),
        }

    def assert_unchanged(self, before, label):
        after = self.snapshot()
        for key in before:
            self.assertEqual(before[key], after[key], "%s: %s changed" % (label, key))

    def scenarios(self, with_record):
        for name in ("antigravity x3", "default hosts", "rollback then apply twice"):
            with self.subTest(name=name, with_record=with_record):
                self.home = self.base / ("home-%s-%s" % (name.replace(" ", "-"), with_record))
                self.home.mkdir()
                self.checkout = Path(atlasctl.paths(self.home)["checkout"])
                self.dest = self.home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"
                self.state = Path(atlasctl.paths(self.home)["state"])
                self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "plugin-roots.json"
                self.install()
                if name == "rollback then apply twice":
                    atlasctl.rollback(self.home)
                    self.assertTrue(self.dest.is_symlink())
                    atlasctl.apply(self.home, "main", hosts=self.ALL)  # migrates again
                if with_record:
                    self.add_resolved_record()
                before = self.snapshot()
                calls = len(self.agy_calls())
                if name == "antigravity x3":
                    for _ in range(3):
                        atlasctl.apply(self.home, "main", hosts=("antigravity",))
                        self.assert_unchanged(before, name)
                elif name == "default hosts":
                    atlasctl.apply(self.home, "main")
                    self.assert_unchanged(before, name)
                else:
                    atlasctl.apply(self.home, "main", hosts=self.ALL)  # the second: a no-op
                    self.assert_unchanged(before, name)
                self.assertEqual([c for c in self.agy_calls()[calls:] if c[:2] != ["plugin", "list"]],
                                 [], name)

    def test_without_a_recovery_record(self):
        self.scenarios(with_record=False)

    def test_with_a_carried_resolved_recovery_record(self):
        self.scenarios(with_record=True)


class TestNoOpBoundaries(_AgyFixture):
    """The no-op path must not swallow real work (round-4 sweep survivors)."""

    ALL = ("claude", "codex", "opencode", "antigravity")

    def healthy(self):
        self.v490_install()
        self.add_bundle()
        atlasctl.apply(self.home, "main", hosts=self.ALL)

    def test_a_tampered_installed_copy_is_repaired_not_skipped(self):
        self.healthy()
        bundle = self.checkout / "dist" / "antigravity"
        (self.dest / "tampered.txt").write_text("local edit")
        atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertEqual(atlasctl._tree_digest(self.dest), atlasctl._tree_digest(bundle))

    def test_a_dropped_opencode_root_is_re_registered(self):
        self.healthy()
        pluginroot.unregister("opencode", data_home=self.receipt.parent.parent)
        atlasctl.apply(self.home, "main")
        self.assertEqual(json.loads(self.receipt.read_text())["opencode"],
                         str(self.checkout.resolve()))

    def test_in_process_recovery_rolls_back_the_root_receipt(self):
        self.v490_install()
        self.add_bundle()
        real, calls = atlasctl._write_json, []

        def final_write_fails(path, value):
            calls.append(path)
            if value.get("status") == "installed" and value.get("antigravity", {}).get("root"):
                raise OSError("simulated: disk full on the final receipt write")
            return real(path, value)
        with mock.patch.object(atlasctl, "_write_json", final_write_fails):
            with self.assertRaises(OSError):
                atlasctl.apply(self.home, "main", hosts=("antigravity",))
        self.assertTrue(self.dest.is_symlink())
        journal = json.loads(self.state.read_text())
        self.assertTrue(journal["antigravity_recovery"]["set_aside"])  # the recovery branch ran
        roots = json.loads(self.receipt.read_text()) if self.receipt.exists() else {}
        self.assertNotIn("antigravity", roots)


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
        # Idempotent apply compares these two digests: agy must copy byte-for-byte.
        self.assertEqual(atlasctl._tree_digest(dest), atlasctl._tree_digest(bundle))
        self.assertEqual(sorted(entry["skills"]), ["atlas", "atlas-resume", "atlas-weave"])
        self.assertEqual(len(entry["agents"]), 7)
        atlasctl._host_run(["agy", "plugin", "uninstall", "atlas-orchestrator"], self.home)
        os.rename(moved, dest)
        self.assertTrue(dest.is_symlink())


if __name__ == "__main__":
    unittest.main()
