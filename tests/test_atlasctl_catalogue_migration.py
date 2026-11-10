"""B9 (#48): migrating a REAL pre-B9 install once the old catalogue is gone.

The B7 tests (`tests/test_atlasctl_pruning.py`) prove the pruning rules on synthetic
one-package fixtures. These tests prove the migration B9 actually ships, on the real
install shape:

* the OLD side is the tree at ``PRE_B9`` (``0912ef7``, the integration branch B9 was
  cut from), read straight from Git: every native skill, role and the full
  116-package / 153-entry OpenCode and Codex catalogue layout, the registry, and the
  plugin manifests. The old install is made by the OLD installer -- ``atlasctl.py``,
  ``ownership.py`` and ``pluginroot.py`` from that same commit, run as a subprocess --
  so its receipt is the receipt v4.10-era Atlas really wrote. Only catalogue payload
  other than each ``SKILL.md`` is left out (the 73 MB ``xlsx`` binary among it): it is
  never a link target, and the names, nesting and counts the old installer validates
  are kept exactly.
* the NEW side is what THIS checkout's ``atlasctl._link_specs`` links, copied from the
  working tree, so the target release is B9 itself, not a description of it.
* the copy-installer case is modelled on the out-of-repository OpenCode copy
  installer's receipt (`opencode-install.json`): three native copies, 114 catalogue
  copies, 37 GitLab shims, seven agents under ``agents/`` and the two grilling names
  skipped because the user already had their own.

Host CLIs are never run: the old installer gets fake ``claude``/``codex`` binaries on
PATH, the new one a mocked ``_host_run``; every HOME is a temporary directory.

``PRE_B9`` must be resolvable. CI checks out full history (`fetch-depth: 0`); a
shallow clone cannot build the fixture and these tests FAIL, loudly, rather than
skip -- "could not check" is not "checked" (engineering rule 2.7).
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import atlasctl

ROOT = pathlib.Path(__file__).resolve().parents[1]
PRE_B9 = "0912ef7"
THREE = ("atlas", "atlas-resume", "atlas-weave")
OLD_INSTALLER = ("scripts/__init__.py", "scripts/atlasctl.py", "scripts/ownership.py",
                 "scripts/pluginroot.py")
PLUGIN_ROOT_FILES = ("scripts/__init__.py", "scripts/verdict.py", ".claude-plugin/plugin.json",
                     ".codex-plugin/plugin.json")


def _git(*args, cwd=ROOT, **kw):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, **kw).stdout


def _materialize(rev: str, paths: tuple[str, ...], dest: pathlib.Path, keep=lambda rel: True) -> int:
    """Write the blobs of ``paths`` at ``rev`` under ``dest`` (modes kept); return the count."""
    try:
        listing = _git("ls-tree", "-r", "-z", rev, "--", *paths)
    except subprocess.CalledProcessError as exc:
        raise AssertionError("cannot read %s from Git history (shallow clone?): %s"
                             % (rev, exc.stderr.decode(errors="replace"))) from exc
    entries = []
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, rel = record.split(b"\t", 1)
        mode, kind, sha = meta.split()
        rel = rel.decode()
        if kind == b"blob" and keep(rel):
            entries.append((mode.decode(), sha.decode(), rel))
    if not entries:
        raise AssertionError("no files for %s at %s" % (paths, rev))
    batch = subprocess.run(["git", "cat-file", "--batch"], cwd=str(ROOT), check=True,
                           input="".join(sha + "\n" for _, sha, _ in entries).encode(),
                           capture_output=True).stdout
    offset = 0
    for mode, sha, rel in entries:
        header_end = batch.index(b"\n", offset)
        size = int(batch[offset:header_end].split()[2])
        body = batch[header_end + 1:header_end + 1 + size]
        offset = header_end + 1 + size + 1
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        if mode == "100755":
            target.chmod(0o755)
    return len(entries)


def _old_shape(dest: pathlib.Path) -> None:
    def keep(rel):
        if "/catalogue/" in rel:
            return rel.endswith("/.atlas-catalogue.json") or rel.rsplit("/", 1)[-1] == "SKILL.md"
        return True
    _materialize(PRE_B9, ("runtimes/codex/skill", "runtimes/codex/catalogue",
                          "runtimes/opencode/skill", "runtimes/opencode/agent",
                          "runtimes/opencode/catalogue", "references/skill-registry.json",
                          *PLUGIN_ROOT_FILES), dest, keep)


def _new_shape(dest: pathlib.Path) -> None:
    """Everything THIS checkout's installer links for Codex and OpenCode, from the tree."""
    specs = atlasctl._link_specs(dest / "unused-home", ROOT)
    sources = {source for host in ("codex", "opencode") for source, _ in specs[host]}
    sources.update(ROOT / rel for rel in PLUGIN_ROOT_FILES)
    for source in sorted(sources):
        rel = source.relative_to(ROOT)
        if source.is_dir():
            shutil.copytree(source, dest / rel, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest / rel)


def _snapshot(base: pathlib.Path, *, skip=()) -> dict[str, object]:
    """Every entry under ``base``: file bytes digest, or ('link', target) for symlinks."""
    out: dict[str, object] = {}
    for dirpath, dirnames, filenames in os.walk(base):
        here = pathlib.Path(dirpath)
        if any(str(here).startswith(str(s)) for s in skip):
            dirnames[:] = []
            continue
        for name in list(dirnames):
            path = here / name
            if path.is_symlink():
                out[str(path)] = ("link", os.readlink(path))
                dirnames.remove(name)
        for name in filenames:
            path = here / name
            if path.is_symlink():
                out[str(path)] = ("link", os.readlink(path))
            else:
                out[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class _MigrationFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.repo = self.base / "upstream"
        self.repo.mkdir()
        self.rgit("init", "-q", "-b", "main")
        self.rgit("config", "user.email", "fixture@example.invalid")
        self.rgit("config", "user.name", "Fixture")
        _old_shape(self.repo)
        self.old_sha = self.commit("pre-B9 shape from " + PRE_B9)
        self.rgit("tag", "v-old")
        self.rgit("rm", "-r", "-q", ".")
        _new_shape(self.repo)
        self.new_sha = self.commit("B9 shape from this checkout")
        self.checkout = pathlib.Path(atlasctl.paths(self.home)["checkout"])
        self.state = pathlib.Path(atlasctl.paths(self.home)["state"])
        self.data = self.home / ".local" / "share" / "atlas-orchestrator"
        self.opencode = self.home / ".config" / "opencode"
        self.codex = self.home / ".codex"
        for patcher in (mock.patch.object(atlasctl, "REPO", str(self.repo)),
                        mock.patch.object(atlasctl, "_host_run", lambda args, home: None),
                        mock.patch.object(atlasctl, "_host_output",
                                          side_effect=AssertionError("real host query"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def rgit(self, *args):
        return _git(*args, cwd=self.repo, text=True).strip()

    def commit(self, message):
        self.rgit("add", "-A")
        self.rgit("commit", "-qm", message)
        return self.rgit("rev-parse", "HEAD")

    def old_catalogue_names(self) -> set[str]:
        listing = _git("ls-tree", "-d", "--name-only", PRE_B9, "runtimes/opencode/catalogue/", text=True)
        return {line.rsplit("/", 1)[-1] for line in listing.split()}

    def user_files(self) -> None:
        """Seed what Atlas must never touch: user skills, settings, a separate upstream plugin."""
        seeds = {
            self.codex / "skills" / "user-custom" / "SKILL.md": "my codex skill\n",
            self.codex / "config.toml": "model = \"user-choice\"\n",
            self.home / ".agents" / "skills" / "grilling" / "SKILL.md": "upstream grilling (Codex)\n",
            self.opencode / "skills" / "user-custom" / "SKILL.md": "my opencode skill\n",
            self.opencode / "opencode.json": "{\"plugin\": [\"superpowers\"]}\n",
            self.opencode / "plugins" / "mattpocock-skills" / "skills" / "tdd" / "SKILL.md": "upstream tdd\n",
            self.home / ".claude" / "settings.json": "{\"user\": true}\n",
        }
        for path, text in seeds.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def user_snapshot(self) -> dict[str, object]:
        return _snapshot(self.home, skip=(self.data,))


class TestRealLinkInstallMigration(_MigrationFixture):
    """Codex and OpenCode links made by the pre-B9 installer itself."""

    def setUp(self):
        super().setUp()
        self.old_install()
        self.user_files()
        # The user replaced one Atlas link with their own same-named skill: the
        # receipt still lists the path, but it is no longer Atlas's.
        replaced = self.opencode / "skills" / "code-mentor"
        self.assertTrue(replaced.is_symlink())
        replaced.unlink()
        replaced.mkdir()
        (replaced / "SKILL.md").write_text("the user's own code-mentor\n")
        self.receipt = json.loads(self.state.read_text())
        self.old_links = set(self.receipt["links"])
        self.user_before = {k: v for k, v in self.user_snapshot().items()
                            if not isinstance(v, tuple)}

    def old_install(self):
        installer = self.base / "old-installer"
        _materialize(PRE_B9, OLD_INSTALLER, installer)
        fakebin = self.base / "fakebin"
        fakebin.mkdir()
        for tool in ("claude", "codex", "agy", "opencode"):
            shim = fakebin / tool
            shim.write_text("#!/bin/sh\nexit 0\n")
            shim.chmod(0o755)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("XDG_", "PYTHON", "CODEX_", "CLAUDE_", "GIT_"))}
        env.update(HOME=str(self.home), PATH="%s:/usr/bin:/bin" % fakebin)
        result = subprocess.run(
            [sys.executable, "-I", str(installer / "scripts" / "atlasctl.py"), "apply",
             "--home", str(self.home), "--repo", str(self.repo), "--ref", "v-old",
             "--hosts", "codex", "opencode"],
            env=env, cwd=str(self.base), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def catalogue_links(self) -> set[str]:
        """The old receipt's links that only the catalogue or a retired override served."""
        keep = {str(self.codex / "skills" / n) for n in THREE}
        keep |= {str(self.opencode / "skills" / n) for n in THREE}
        keep |= {l for l in self.old_links if "/agent/" in l}
        return self.old_links - keep

    def test_the_old_installer_made_the_real_pre_b9_shape(self):
        # Guard the fixture itself (rule 2.5): the population is the real one.
        names = self.old_catalogue_names()
        self.assertEqual(len(names), 116)
        self.assertIn("gitlab-cli-skills", names)
        opencode_links = {l for l in self.old_links if l.startswith(str(self.opencode / "skills"))}
        self.assertEqual(len(opencode_links), 114 + 5)
        codex_links = {l for l in self.old_links if l.startswith(str(self.codex))}
        self.assertEqual(len(codex_links), 5)
        self.assertEqual(len(self.catalogue_links()), 114 + 2 + 2)

    def test_apply_prunes_exactly_the_atlas_owned_catalogue_links_into_a_backup(self):
        before = {p: os.readlink(p) for p in self.catalogue_links()
                  if pathlib.Path(p).is_symlink()}
        result = atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        prune = result["prune"]
        self.assertEqual(prune["status"], "ok")
        self.assertEqual(prune["unowned"], [])
        # Exactly the links that are still Atlas's: every catalogue link except the
        # one the user replaced.
        self.assertEqual(set(prune["removed"]), set(before))
        self.assertNotIn(str(self.opencode / "skills" / "code-mentor"), prune["removed"])
        backup = pathlib.Path(prune["backup"])
        manifest = json.loads((backup / "manifest.json").read_text())
        recorded = {item["original"]: item["backup"] for item in manifest["removals"]}
        self.assertEqual(set(recorded), set(before))
        for original, target in before.items():
            self.assertFalse(os.path.lexists(original), original)
            self.assertEqual(os.readlink(recorded[original]), target)
        # What is left in each host is the three Atlas skills plus the user's own.
        self.assertEqual(sorted(p.name for p in (self.codex / "skills").iterdir()),
                         sorted([*THREE, "user-custom"]))
        self.assertEqual(sorted(p.name for p in (self.opencode / "skills").iterdir()),
                         sorted([*THREE, "code-mentor", "user-custom"]))
        for host_dir in (self.codex / "skills", self.opencode / "skills"):
            for name in THREE:
                link = host_dir / name
                self.assertTrue(link.is_symlink() and link.resolve().is_relative_to(self.checkout))
        # User skills, the user's replacement, settings and the upstream plugin are byte-identical.
        after = self.user_snapshot()
        for path, digest in self.user_before.items():
            self.assertEqual(after.get(path), digest, path)
        self.assertEqual((self.opencode / "skills" / "code-mentor" / "SKILL.md").read_text(),
                         "the user's own code-mentor\n")

    def test_a_second_apply_changes_nothing(self):
        atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        receipt = self.state.read_bytes()
        home_before = _snapshot(self.home)
        atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        self.assertEqual(self.state.read_bytes(), receipt)
        self.assertEqual(_snapshot(self.home), home_before)

    def test_rollback_restores_every_pruned_entry(self):
        before = {p: os.readlink(p) for p in self.catalogue_links()
                  if pathlib.Path(p).is_symlink()}
        atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        state = atlasctl.rollback(self.home)
        self.assertEqual(state["current"], self.old_sha)
        for original, target in before.items():
            self.assertTrue(pathlib.Path(original).is_symlink(), original)
            self.assertEqual(os.readlink(original), target)
            self.assertTrue(pathlib.Path(original).resolve().is_dir(), original)
        after = self.user_snapshot()
        for path, digest in self.user_before.items():
            self.assertEqual(after.get(path), digest, path)
        # And the migration can be redone from the rolled-back state.
        again = atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        self.assertEqual(set(again["prune"]["removed"]), set(before))

    def test_missing_receipt_removes_nothing_lists_the_paths_and_exits_unowned(self):
        self.state.unlink()
        home_before = _snapshot(self.home, skip=(self.data,))
        err = []
        with mock.patch("sys.stderr.write", side_effect=err.append), contextlib.redirect_stdout(io.StringIO()):
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "codex", "opencode",
                                  "--ref", "main"])
        # Without a receipt nothing is provable: nothing is moved, every candidate is
        # listed as unowned, and the prune step fails while the install proceeds.
        self.assertEqual(code, atlasctl.EXIT_UNOWNED)
        self.assertEqual(_snapshot(self.home, skip=(self.data,)), home_before)
        text = "".join(err)
        self.assertIn("missing receipt", text)
        for path in self.catalogue_links() - {str(self.opencode / "skills" / "code-mentor")}:
            self.assertIn(path, text)

    def test_suspicious_receipt_removes_nothing_and_lists_every_unowned_path(self):
        receipt = dict(self.receipt, current="0" * 40)
        self.state.write_text(json.dumps(receipt))
        home_before = _snapshot(self.home, skip=(self.data,))
        plan = atlasctl.plan(self.home, "main", hosts=("codex", "opencode"))
        self.assertEqual(plan["prune"]["status"], "failed")
        self.assertEqual(plan["prune"]["removals"], [])
        self.assertTrue(set(self.catalogue_links()) - {str(self.opencode / "skills" / "code-mentor")}
                        <= set(plan["prune"]["unowned"]))
        for path in plan["prune"]["unowned"]:
            self.assertIn("hash mismatch", plan["prune"]["reasons"][path])
        err = []
        with mock.patch("sys.stderr.write", side_effect=err.append), contextlib.redirect_stdout(io.StringIO()):
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "codex", "opencode",
                                  "--ref", "main"])
        self.assertEqual(code, atlasctl.EXIT_UNOWNED)
        text = "".join(err)
        self.assertIn("not proven Atlas-owned", text)
        self.assertIn("hash mismatch", text)
        for path in self.catalogue_links() - {str(self.opencode / "skills" / "code-mentor")}:
            self.assertIn(path, text)
            self.assertTrue(os.path.lexists(path), path)
        snapshot = _snapshot(self.home, skip=(self.data,))
        for path, value in home_before.items():
            if path.startswith(str(self.checkout)):
                continue
            self.assertEqual(snapshot.get(path), value, path)


class TestRealCopyInstallMigration(_MigrationFixture):
    """OpenCode copies made by the out-of-repository copy installer, with its receipt."""

    def setUp(self):
        super().setUp()
        _git("clone", "-q", str(self.repo), str(self.checkout), cwd=self.base)
        _git("-C", str(self.checkout), "checkout", "-q", "--detach", "v-old", cwd=self.base)
        self.user_files()
        skills, agents = self.opencode / "skills", self.opencode / "agents"
        # The user's own grilling skill made the copy installer skip both grilling names.
        (skills / "grilling").mkdir(parents=True)
        (skills / "grilling" / "SKILL.md").write_text("Superpowers grilling, the user's\n")
        files, entries = [], []

        def copy(source: pathlib.Path, dest: pathlib.Path, kind: str, key: str = "skills"):
            if source.is_dir():
                shutil.copytree(source, dest)
                written = sorted(p for p in dest.rglob("*") if p.is_file())
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
                written = [dest]
            for path in written:
                data = path.read_bytes()
                files.append({"path": str(path), "sha256": hashlib.sha256(data).hexdigest(),
                              "size": len(data)})
            entry = {"id": dest.name.removesuffix(".md"), "path": str(dest)}
            if key == "skills":
                entry["kind"] = kind
            entries.append((key, entry))

        old = self.checkout
        for name in THREE:
            copy(old / "runtimes/opencode/skill" / name, skills / name, "native")
        for package in sorted((old / "runtimes/opencode/catalogue").iterdir()):
            if package.is_dir() and package.name not in ("grill-me", "grilling"):
                copy(package, skills / package.name, "catalogue")
        for nested in sorted((old / "runtimes/opencode/catalogue/gitlab-cli-skills").iterdir()):
            if (nested / "SKILL.md").is_file():
                copy(nested, skills / nested.name, "gitlab-shim")
        for role in sorted((old / "runtimes/opencode/agent").glob("*.md")):
            copy(role, agents / role.name, "", key="agents")
        self.copy_receipt = self.data / "opencode-install.json"
        receipt = {
            "schema": 1, "name": "atlas-orchestrator-opencode-copy",
            "installed_at": "2026-11-06T12:57:55+00:00",
            "source": {"checkout": str(self.checkout), "revision": self.old_sha,
                       "describe": "v-old", "dirty": False},
            "config_root": str(self.opencode), "skills_root": str(skills),
            "agents_root": str(agents),
            "skills": [e for k, e in entries if k == "skills"],
            "agents": [e for k, e in entries if k == "agents"],
            "files": files,
            "skipped": [{"id": "grill-me", "reason": "existing Superpowers skill kept"},
                        {"id": "grilling", "reason": "existing Superpowers skill kept"}],
        }
        self.copy_receipt.write_text(json.dumps(receipt))
        self.receipt = receipt
        # One edited copy: the user changed a file inside a copied package.
        self.edited = skills / "code-mentor"
        (self.edited / "SKILL.md").write_text("edited by the user\n")
        self.copied = {e["path"] for e in receipt["skills"] + receipt["agents"]}
        self.user_before = {k: v for k, v in self.user_snapshot().items()
                            if not isinstance(v, tuple) and not any(
                                k == c or k.startswith(c + os.sep) for c in self.copied)}

    def test_the_copy_fixture_has_the_real_copy_installer_shape(self):
        kinds = [e["kind"] for e in self.receipt["skills"]]
        self.assertEqual((kinds.count("native"), kinds.count("catalogue"), kinds.count("gitlab-shim")),
                         (3, 114, 37))
        self.assertEqual(len(self.receipt["agents"]), 7)

    def test_apply_prunes_hash_matching_copies_and_keeps_edited_and_user_skills(self):
        before = {}
        for path in self.copied - {str(self.edited)}:
            before[path] = _snapshot(pathlib.Path(path)) if pathlib.Path(path).is_dir() else \
                hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
        result = atlasctl.apply(self.home, "main", hosts=("opencode",))
        prune = result["prune"]
        self.assertEqual(prune["status"], "ok")
        self.assertEqual(set(prune["removed"]), set(before))
        self.assertNotIn(str(self.edited), prune["removed"])
        manifest = json.loads((pathlib.Path(prune["backup"]) / "manifest.json").read_text())
        self.assertEqual({i["original"] for i in manifest["removals"]}, set(before))
        # The three native copies were replaced by links into the managed checkout.
        for name in THREE:
            link = self.opencode / "skills" / name
            self.assertTrue(link.is_symlink(), link)
            self.assertTrue(link.resolve().is_relative_to(self.checkout))
        self.assertEqual(sorted(p.name for p in (self.opencode / "skills").iterdir()),
                         sorted([*THREE, "code-mentor", "grilling", "user-custom"]))
        self.assertFalse((self.opencode / "agents").exists() and any((self.opencode / "agents").iterdir()))
        self.assertEqual((self.edited / "SKILL.md").read_text(), "edited by the user\n")
        after = self.user_snapshot()
        for path, digest in self.user_before.items():
            self.assertEqual(after.get(path), digest, path)
        self.assertIn(str(self.edited), prune["reasons"])
        self.assertIn("modified file", prune["reasons"][str(self.edited)])

    def test_a_second_apply_changes_nothing(self):
        atlasctl.apply(self.home, "main", hosts=("opencode",))
        receipt = self.state.read_bytes()
        home_before = _snapshot(self.home)
        with contextlib.redirect_stdout(io.StringIO()):
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        self.assertEqual(code, 0)
        self.assertEqual(self.state.read_bytes(), receipt)
        self.assertEqual(_snapshot(self.home), home_before)

    def test_rollback_restores_every_pruned_copy(self):
        before = {path: _snapshot(pathlib.Path(path)) if pathlib.Path(path).is_dir() else
                  hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
                  for path in self.copied - {str(self.edited)}}
        atlasctl.apply(self.home, "main", hosts=("opencode",))
        state = atlasctl.rollback(self.home)
        self.assertEqual(state["current"], self.old_sha)
        for path, value in before.items():
            p = pathlib.Path(path)
            self.assertFalse(p.is_symlink(), path)
            if p.is_dir():
                restored = _snapshot(p)
                self.assertEqual(sorted(restored.values()), sorted(value.values()), path)
            else:
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), value, path)
        after = self.user_snapshot()
        for path, digest in self.user_before.items():
            self.assertEqual(after.get(path), digest, path)
        again = atlasctl.apply(self.home, "main", hosts=("opencode",))
        self.assertEqual(set(again["prune"]["removed"]), set(before))

    def test_suspicious_copy_receipt_removes_nothing_and_exits_unowned(self):
        for label, mutate in (
                ("hash mismatch", lambda r: r["source"].update(revision="0" * 40)),
                ("outside host roots", lambda r: r["files"].append(
                    {"path": "/etc/passwd", "sha256": "0" * 64, "size": 0})),
                ("invalid schema", lambda r: r.pop("files"))):
            with self.subTest(label=label):
                receipt = json.loads(json.dumps(self.receipt))
                mutate(receipt)
                self.copy_receipt.write_text(json.dumps(receipt))
                home_before = _snapshot(self.home, skip=(self.data,))
                plan = atlasctl.plan(self.home, "main", hosts=("opencode",))
                self.assertEqual(plan["prune"]["status"], "failed")
                self.assertEqual(plan["prune"]["removals"], [])
                self.assertTrue(self.copied - {str(self.edited)} <= set(plan["prune"]["unowned"]))
                for path in plan["prune"]["unowned"]:
                    self.assertIn(label, plan["prune"]["reasons"][path])
                err = []
                with mock.patch("sys.stderr.write", side_effect=err.append), contextlib.redirect_stdout(io.StringIO()):
                    code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode",
                                          "--ref", "main"])
                self.assertNotEqual(code, 0)
                snapshot = _snapshot(self.home, skip=(self.data,))
                for path, value in home_before.items():
                    if not path.startswith(str(self.checkout)):
                        self.assertEqual(snapshot.get(path), value, path)
                self.assertIn(label, "".join(err))

    def test_plan_previews_the_native_copies_as_replaced_not_as_conflicts(self):
        plan = atlasctl.plan(self.home, "main", hosts=("opencode",))
        self.assertEqual(plan["deployment"]["state"], "ready", plan["deployment"])
        for name in THREE:
            self.assertIn(str(self.opencode / "skills" / name), plan["prune"]["removals"])
        self.assertEqual(plan["prune"]["status"], "ok")

    def test_plan_of_an_uninspectable_ref_judges_nothing_obsolete(self):
        plan = atlasctl.plan(self.home, "does-not-exist", hosts=("opencode",))
        self.assertEqual(plan["source"]["state"], "deferred")
        self.assertEqual(plan["prune"], {"removals": [], "unowned": [], "reasons": {},
                                         "status": "deferred"})

    def test_plan_reports_kept_copies_as_conflicts_when_the_prune_step_would_fail(self):
        # The native copies are provable (valid copy receipt), but Codex's receipt is
        # unreadable, so the prune step would fail and move nothing: the copies stay
        # in the way, and the preview must say so rather than promise a replacement.
        stale = self.codex / "skills" / "grill-me"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.symlink_to(self.checkout / "runtimes" / "codex" / "skill" / "grill-me",
                         target_is_directory=True)
        self.state.write_text("{not json")
        plan = atlasctl.plan(self.home, "main", hosts=("codex", "opencode"))
        self.assertEqual(plan["prune"]["status"], "failed")
        self.assertIn(str(stale), plan["prune"]["unowned"])
        for name in THREE:
            self.assertIn(str(self.opencode / "skills" / name), plan["prune"]["removals"])
        self.assertEqual(plan["deployment"]["state"], "blocked")
        for name in THREE:
            self.assertIn(str(self.opencode / "skills" / name), plan["deployment"]["conflicts"])

    def test_a_changed_copy_receipt_is_judged_again(self):
        # The migrated receipt is skipped only while its bytes are the ones recorded.
        atlasctl.apply(self.home, "main", hosts=("opencode",))
        receipt = json.loads(self.copy_receipt.read_text())
        receipt["installed_at"] = "2026-11-09T00:00:00+00:00"  # the copy installer ran again
        self.copy_receipt.write_text(json.dumps(receipt))
        err = []
        with mock.patch("sys.stderr.write", side_effect=err.append), contextlib.redirect_stdout(io.StringIO()):
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        # Its source revision is no longer the checkout's HEAD: suspicious, listed, nothing moved.
        self.assertEqual(code, atlasctl.EXIT_UNOWNED)
        self.assertIn("hash mismatch", "".join(err))
        self.assertIn(str(self.edited), "".join(err))
        self.assertTrue(self.edited.is_dir())

    def test_an_unprovable_path_elsewhere_blocks_replacing_the_native_copies(self):
        # Codex is selected too and its receipt is unreadable: the prune step fails,
        # so NOTHING moves -- including the provable native copies -- and the apply
        # refuses with the reason instead of linking over a copy it kept.
        stale = self.codex / "skills" / "grill-me"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.symlink_to(self.checkout / "runtimes" / "codex" / "skill" / "grill-me",
                         target_is_directory=True)
        self.state.write_text("{not json")
        before = _snapshot(self.home, skip=(self.data,))
        with self.assertRaisesRegex(ValueError, "kept: the prune step failed on .*grill-me") as ctx:
            atlasctl.apply(self.home, "main", hosts=("codex", "opencode"))
        for name in THREE:
            self.assertIn(str(self.opencode / "skills" / name), str(ctx.exception))
        after = _snapshot(self.home, skip=(self.data,))
        self.assertEqual({k: v for k, v in after.items() if not k.startswith(str(self.checkout))},
                         {k: v for k, v in before.items() if not k.startswith(str(self.checkout))})

    def test_missing_copy_receipt_removes_nothing(self):
        self.copy_receipt.unlink()
        home_before = _snapshot(self.home, skip=(self.data,))
        err = []
        with mock.patch("sys.stderr.write", side_effect=err.append), contextlib.redirect_stdout(io.StringIO()):
            code = atlasctl.main(["apply", "--home", str(self.home), "--hosts", "opencode", "--ref", "main"])
        self.assertNotEqual(code, 0)
        snapshot = _snapshot(self.home, skip=(self.data,))
        for path, value in home_before.items():
            if not path.startswith(str(self.checkout)):
                self.assertEqual(snapshot.get(path), value, path)


if __name__ == "__main__":
    unittest.main()
