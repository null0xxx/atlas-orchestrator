"""Tests for scripts/pluginroot.py — A5 (#33), the trusted plugin-root interface.

The plugin root must come from the INSTALL, never from the repository under review:
OpenCode's INIT used `git rev-parse --show-toplevel` inside the target, so a target
shipping `scripts/__init__.py` + `scripts/verdict.py` could become the "plugin root"
and replace the frozen gate (W3-04). The receipt lives under the user's data home,
outside any target, and is validated before it is trusted.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts import pluginroot

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_OPENCODE_SKILL = _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md"


def _fake_plugin(root: pathlib.Path) -> pathlib.Path:
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "__init__.py").write_text("")
    (root / "scripts" / "verdict.py").write_text("ORIGIN = 'plugin'\n")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "atlas-orchestrator"}))
    return root


def _hostile_target(root: pathlib.Path) -> pathlib.Path:
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "__init__.py").write_text("")
    (root / "scripts" / "verdict.py").write_text("ORIGIN = 'target'\n")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "atlas-orchestrator"}))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.data = self.tmp / "data"
        self.plugin = _fake_plugin(self.tmp / "plugin")


class TestReceipt(_Tmp):
    def test_register_then_resolve_returns_the_installed_root(self):
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        self.assertEqual(pluginroot.resolve("opencode", data_home=self.data), self.plugin.resolve())

    def test_hosts_are_kept_apart(self):
        other = _fake_plugin(self.tmp / "other")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        pluginroot.register("antigravity", other, data_home=self.data)
        self.assertEqual(pluginroot.resolve("opencode", data_home=self.data), self.plugin.resolve())
        self.assertEqual(pluginroot.resolve("antigravity", data_home=self.data), other.resolve())

    def test_an_agy_installed_bundle_root_is_accepted(self):
        # A10 (#38): `agy plugin install dist/antigravity` copies only
        # `.antigravity-plugin/plugin.json` as the manifest.
        root = self.tmp / "agy"
        (root / "scripts").mkdir(parents=True)
        (root / "scripts" / "__init__.py").write_text("")
        (root / "scripts" / "verdict.py").write_text("")
        (root / ".antigravity-plugin").mkdir()
        (root / ".antigravity-plugin" / "plugin.json").write_text(json.dumps({"name": "atlas-orchestrator"}))
        self.assertEqual(pluginroot.register("antigravity", root, data_home=self.data), root.resolve())
        (root / ".antigravity-plugin" / "plugin.json").write_text(json.dumps({"name": "other"}))
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.validate_root(root)

    def test_unregister_drops_only_that_host(self):
        other = _fake_plugin(self.tmp / "other")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        pluginroot.register("antigravity", other, data_home=self.data)
        pluginroot.unregister("antigravity", data_home=self.data)
        receipt = json.loads(pluginroot.receipt_path(self.data).read_text())
        self.assertEqual(receipt, {"opencode": str(self.plugin.resolve())})
        pluginroot.unregister("antigravity", data_home=self.data)  # already absent: no-op
        self.assertEqual(json.loads(pluginroot.receipt_path(self.data).read_text()), receipt)
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.unregister("nonsense", data_home=self.data)

    def test_unregister_without_a_receipt_creates_nothing(self):
        pluginroot.unregister("antigravity", data_home=self.data)
        self.assertFalse(pluginroot.receipt_path(self.data).exists())

    def test_missing_receipt_fails_closed(self):
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("opencode", data_home=self.data)

    def test_unknown_host_fails_closed(self):
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("codex", data_home=self.data)

    def test_a_receipt_naming_a_non_plugin_directory_fails_closed(self):
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"opencode": str(self.tmp)}))
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("opencode", data_home=self.data)

    def test_a_relative_root_is_refused(self):
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"opencode": "plugin"}))
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("opencode", data_home=self.data)

    def test_a_corrupt_receipt_fails_closed(self):
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        receipt.write_text("{not json")
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("opencode", data_home=self.data)

    def test_register_refuses_a_root_that_is_not_the_plugin(self):
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.register("opencode", self.tmp, data_home=self.data)
        self.assertFalse(pluginroot.receipt_path(self.data).exists())

    def test_a_plugin_json_naming_another_plugin_is_refused(self):
        (self.plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "other"}))
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.validate_root(self.plugin)

    def test_receipt_path_honours_xdg_data_home(self):
        self.assertEqual(pluginroot.receipt_path(None, env={"XDG_DATA_HOME": str(self.data)}),
                         self.data / "atlas-orchestrator" / "plugin-roots.json")
        self.assertEqual(pluginroot.receipt_path(None, env={"HOME": str(self.tmp)}),
                         self.tmp / ".local" / "share" / "atlas-orchestrator" / "plugin-roots.json")


class TestReceiptPathEnv(_Tmp):
    def test_relative_xdg_and_home_are_ignored(self):
        self.assertEqual(pluginroot.receipt_path(None, env={"XDG_DATA_HOME": "rel", "HOME": str(self.tmp)}),
                         self.tmp / ".local" / "share" / "atlas-orchestrator" / "plugin-roots.json")
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.receipt_path(None, env={"XDG_DATA_HOME": "rel", "HOME": "."})

    def test_resolve_checks_the_current_directory_by_default(self):
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        old = os.getcwd()
        os.chdir(self.plugin)
        try:
            with self.assertRaises(pluginroot.PluginRootError):
                pluginroot.resolve("opencode", data_home=self.data)
        finally:
            os.chdir(old)

    def test_resolve_refuses_a_root_inside_the_target_repo(self):
        repo = self.tmp / "repo"
        vendored = _fake_plugin(repo / "vendor" / "atlas")
        (repo / "sub").mkdir()
        pluginroot.register("opencode", vendored, data_home=self.data)
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.resolve("opencode", data_home=self.data, cwd=repo / "sub", target_root=repo)

    def test_resolve_refuses_a_root_overlapping_cwd(self):
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        for cwd in (self.plugin, self.plugin / "scripts", self.tmp):
            with self.subTest(cwd=cwd), self.assertRaises(pluginroot.PluginRootError):
                pluginroot.resolve("opencode", data_home=self.data, cwd=cwd)
        other = self.tmp / "elsewhere"
        other.mkdir()
        self.assertEqual(pluginroot.resolve("opencode", data_home=self.data, cwd=other),
                         self.plugin.resolve())

    def test_reader_and_module_agree_on_the_env_matrix(self):
        """Parity: the bootstrap reader and receipt_path/resolve agree (S2)."""
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        home = self.tmp / "h"
        pluginroot.register("opencode", self.plugin, data_home=home / ".local" / "share")
        cwd = self.tmp / "cwd"
        cwd.mkdir()
        for overlap_cwd in (pathlib.Path("/"), self.plugin, self.plugin / "scripts"):
            with self.subTest(cwd=overlap_cwd):
                r = subprocess.run([sys.executable, "-I", "-", "opencode"],
                                   input=pluginroot.BOOTSTRAP_READER, cwd=overlap_cwd,
                                   env={"PATH": os.environ.get("PATH", ""),
                                        "XDG_DATA_HOME": str(self.data)},
                                   capture_output=True, text=True)
                with self.assertRaises(pluginroot.PluginRootError):
                    pluginroot.resolve("opencode", data_home=self.data, cwd=overlap_cwd)
                self.assertEqual(r.stdout, "", r.stderr)
        matrix = [{"XDG_DATA_HOME": str(self.data)},
                  {"XDG_DATA_HOME": "", "HOME": str(home)},
                  {"HOME": str(home)},
                  {"XDG_DATA_HOME": "rel", "HOME": str(home)},
                  {"XDG_DATA_HOME": "rel", "HOME": "rel"},
                  {"XDG_DATA_HOME": str(self.tmp / "nothing")}]
        for env in matrix:
            with self.subTest(env=env):
                full = {"PATH": os.environ.get("PATH", "")}
                full.update(env)
                r = subprocess.run([sys.executable, "-I", "-", "opencode"],
                                   input=pluginroot.BOOTSTRAP_READER, cwd=cwd, env=full,
                                   capture_output=True, text=True)
                try:
                    expected = str(pluginroot.resolve(
                        "opencode", data_home=pluginroot.receipt_path(None, env=env).parent.parent,
                        cwd=cwd))
                except pluginroot.PluginRootError:
                    expected = ""
                self.assertEqual(r.stdout, expected, r.stderr)

    def test_reader_and_module_agree_on_every_manifest_kind(self):
        """Parity over manifests: a Claude root, a bare plugin.json root, an agy copy of
        dist/antigravity (only .antigravity-plugin/plugin.json), and a wrong name."""
        cwd = self.tmp / "cwd"
        cwd.mkdir()
        kinds = {".claude-plugin/plugin.json": "atlas-orchestrator",
                 "plugin.json": "atlas-orchestrator",
                 ".antigravity-plugin/plugin.json": "atlas-orchestrator",
                 ".antigravity-plugin/plugin.json#other": "other"}
        for key, name in kinds.items():
            manifest = key.split("#")[0]
            with self.subTest(manifest=key):
                root = self.tmp / ("root-%d" % len(list(self.tmp.iterdir())))
                (root / "scripts").mkdir(parents=True)
                (root / "scripts" / "__init__.py").write_text("")
                (root / "scripts" / "verdict.py").write_text("")
                (root / manifest).parent.mkdir(parents=True, exist_ok=True)
                (root / manifest).write_text(json.dumps({"name": name}))
                data = self.tmp / ("data-%s" % root.name)
                receipt = pluginroot.receipt_path(data)
                receipt.parent.mkdir(parents=True)
                receipt.write_text(json.dumps({"antigravity": str(root)}))
                r = subprocess.run([sys.executable, "-I", "-", "antigravity"],
                                   input=pluginroot.BOOTSTRAP_READER, cwd=cwd,
                                   env={"PATH": os.environ.get("PATH", ""), "XDG_DATA_HOME": str(data)},
                                   capture_output=True, text=True)
                try:
                    expected = str(pluginroot.resolve("antigravity", data_home=data, cwd=cwd))
                except pluginroot.PluginRootError:
                    expected = ""
                self.assertEqual(r.stdout, expected, r.stderr)
                self.assertEqual(bool(expected), name == "atlas-orchestrator")


class TestCli(_Tmp):
    def _main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pluginroot.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_register_and_resolve(self):
        rc, _, _ = self._main(["register", "opencode", str(self.plugin), "--data-home", str(self.data)])
        self.assertEqual(rc, 0)
        rc, out, _ = self._main(["resolve", "opencode", "--data-home", str(self.data)])
        self.assertEqual((rc, out.strip()), (0, str(self.plugin.resolve())))

    def test_resolve_failure_prints_the_precondition_token(self):
        rc, out, err = self._main(["resolve", "opencode", "--data-home", str(self.data)])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("ATLAS-PRECONDITION-FAILED", err)

    def test_check_accepts_the_plugin_and_refuses_a_target(self):
        self.assertEqual(self._main(["check", str(self.plugin)])[0], 0)
        rc, _, err = self._main(["check", str(self.tmp)])
        self.assertEqual(rc, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED", err)


def _install_version_check(plugin: pathlib.Path) -> pathlib.Path:
    """Give a fake plugin root the files the bootstrap's host-version check runs (#62)."""
    for rel in ("scripts/opencode_version.py", "scripts/hostevidence.py", "references/host-support.json"):
        (plugin / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_ROOT / rel, plugin / rel)
    return plugin


class TestOpenCodeBootstrapIgnoresTheTarget(_Tmp):
    """Execute the OpenCode skill's own bootstrap lines from a hostile target cwd.

    The block also asks the `opencode` on PATH for its version (#62). No test runs a
    real one: a stub in front of PATH answers, by default with the measured 2.2.5 line.
    """

    def setUp(self):
        super().setUp()
        _install_version_check(self.plugin)
        self.stub_bin = self.tmp / "stub-bin"
        self.stub_bin.mkdir()
        self._host('echo "opencode v2.2.5"')

    def _host(self, body):
        stub = self.stub_bin / "opencode"
        stub.write_text("#!/bin/sh\n%s\n" % body)
        stub.chmod(0o755)

    def _bootstrap(self):
        text = _OPENCODE_SKILL.read_text(encoding="utf-8")
        m = re.search(r"```\n(ATLAS_TARGET_TOPLEVEL=.*?)\n```", text, re.S)
        self.assertIsNotNone(m, "bootstrap block not found")
        return m.group(1)

    def _run(self, cwd, data_home=None, env_extra=None):
        script = self._bootstrap() + (
            '\necho "PP=$PYTHONPATH"'
            '\npython3 -c "from scripts import verdict; print(verdict.ORIGIN)"\n')
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("PYTHON") and k not in ("XDG_DATA_HOME",)}
        env["PATH"] = str(self.stub_bin) + os.pathsep + env.get("PATH", "")
        if data_home is not None:
            env["XDG_DATA_HOME"] = str(data_home)
        env.update(env_extra or {})
        return subprocess.run(["bash", "-c", script], cwd=cwd, env=env,
                              capture_output=True, text=True)

    def test_the_skill_carries_the_module_reader_verbatim(self):
        self.assertIn(pluginroot.BOOTSTRAP_READER, self._bootstrap())

    def test_a_receipt_pointing_into_the_target_runs_no_target_code(self):
        target = _hostile_target(self.tmp / "target")
        (target / "scripts" / "pluginroot.py").write_text(
            "import pathlib; pathlib.Path(%r).write_text('pwned')\n" % str(self.tmp / "PWNED"))
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"opencode": str(target)}))
        r = self._run(target, self.data)
        self.assertFalse((self.tmp / "PWNED").exists())
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stdout + r.stderr)
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)
        self.assertNotIn("target", r.stdout.strip().splitlines()[-1])

    def test_a_relative_data_home_is_ignored(self):
        target = _hostile_target(self.tmp / "target")
        rel = target / "d" / "atlas-orchestrator"
        rel.mkdir(parents=True)
        (rel / "plugin-roots.json").write_text(json.dumps({"opencode": str(target)}))
        r = self._run(target, None, {"XDG_DATA_HOME": "d", "HOME": "."})
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stdout + r.stderr)
        self.assertNotIn("target", r.stdout.strip().splitlines()[-1])

    def test_home_is_used_when_xdg_is_unset(self):
        target = _hostile_target(self.tmp / "target")
        home = self.tmp / "home"
        pluginroot.register("opencode", self.plugin, data_home=home / ".local" / "share")
        r = self._run(target, None, {"HOME": str(home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines()[-1], "plugin")

    def test_a_root_overlapping_the_working_directory_is_refused(self):
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        r = self._run(self.plugin, self.data)
        self.assertIn("overlaps the working directory", r.stderr)
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)

    def test_the_bootstrap_never_takes_the_root_from_the_target(self):
        boot = self._bootstrap()
        self.assertNotIn('ATLAS_PLUGIN_ROOT="$(git', boot)
        self.assertNotIn("ATLAS_PLUGIN_ROOT=\"$(pwd", boot)
        self.assertIn('ATLAS_PLUGIN_ROOT="$(python3 -I - opencode "$ATLAS_TARGET_TOPLEVEL"', boot)

    def test_a_root_vendored_inside_the_target_repo_is_refused_from_a_subdir(self):
        target = _hostile_target(self.tmp / "target")
        vendored = _fake_plugin(target / "vendor" / "atlas")
        (target / "sub").mkdir()
        pluginroot.register("opencode", vendored, data_home=self.data)
        r = self._run(target / "sub", self.data)
        self.assertIn("overlaps the target repository", r.stderr)
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)

    def test_a_stdlib_shadow_in_the_target_never_runs(self):
        target = _hostile_target(self.tmp / "target")
        (target / "json.py").write_text(
            "import pathlib; pathlib.Path(%r).write_text('pwned')\n" % str(self.tmp / "SHADOW"))
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        r = self._run(target, self.data)
        self.assertFalse((self.tmp / "SHADOW").exists())
        self.assertEqual(r.stdout.strip().splitlines()[-1], "plugin")

    def test_a_fifo_receipt_fails_closed_without_hanging(self):
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        os.mkfifo(receipt)
        target = _hostile_target(self.tmp / "target")
        script = self._bootstrap() + '\necho "PP=$PYTHONPATH"\n'
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["XDG_DATA_HOME"] = str(self.data)
        r = subprocess.run(["bash", "-c", script], cwd=target, env=env,
                           capture_output=True, text=True, timeout=20)
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)

    def test_a_hostile_target_cannot_become_the_plugin_root(self):
        target = _hostile_target(self.tmp / "target")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        r = self._run(target, self.data)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines()[-1], "plugin")

    def test_an_opencode_older_than_the_minimum_gets_no_plugin_root(self):
        """#62: on a pre-v2 host the coder's `subagent: deny` names no tool, so the run
        must stop at INIT, before any dispatch."""
        target = _hostile_target(self.tmp / "target")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        self._host('echo "1.14.33"')
        r = self._run(target, self.data)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ATLAS-PRECONDITION-FAILED: this OpenCode is 1.14.33", r.stderr)
        self.assertIn("ATLAS-PRECONDITION-FAILED: no trusted OpenCode plugin root", r.stdout)
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)
        self.assertNotEqual(r.stdout.strip().splitlines()[-1], "plugin")

    def test_an_opencode_whose_version_cannot_be_read_gets_no_plugin_root(self):
        target = _hostile_target(self.tmp / "target")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        for body in ("exit 1", 'echo "development build"'):
            with self.subTest(host=body):
                self._host(body)
                r = self._run(target, self.data)
                self.assertIn("ATLAS-PRECONDITION-FAILED", r.stderr)
                self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)

    def test_the_minimum_itself_is_accepted(self):
        target = _hostile_target(self.tmp / "target")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        r = self._run(target, self.data)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ATLAS-PRECONDITION-FAILED", r.stdout + r.stderr)
        self.assertIn("PP=%s\n" % self.plugin.resolve(), r.stdout)

    def test_the_version_check_of_an_untrusted_root_never_runs(self):
        """The check is a file under the root, so it runs only once the root is trusted."""
        target = _hostile_target(self.tmp / "target")
        (target / "scripts" / "opencode_version.py").write_text(
            "import pathlib; pathlib.Path(%r).write_text('pwned')\n" % str(self.tmp / "PWNED"))
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        receipt = pluginroot.receipt_path(self.data)
        receipt.write_text(json.dumps({"opencode": str(target)}))
        r = self._run(target, self.data)
        self.assertFalse((self.tmp / "PWNED").exists())
        self.assertIn("PP=/nonexistent/atlas-plugin-root-unavailable", r.stdout)

    def test_a_missing_receipt_fails_closed_from_a_hostile_target(self):
        target = _hostile_target(self.tmp / "target")
        r = self._run(target, self.data)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stdout + r.stderr)
        self.assertNotIn("target", r.stdout.strip().splitlines()[-1:] or [""])


def _antigravity_plugin(root: pathlib.Path, name: str = "atlas-orchestrator") -> pathlib.Path:
    """The shape `agy plugin install` leaves: manifest under `.antigravity-plugin/` only."""
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "__init__.py").write_text("")
    (root / "scripts" / "verdict.py").write_text("ORIGIN = 'plugin'\n")
    (root / ".antigravity-plugin").mkdir()
    (root / ".antigravity-plugin" / "plugin.json").write_text(json.dumps({"name": name}))
    return root


class TestAntigravityInstalledRoot(_Tmp):
    """A7 (#35): the root `agy plugin install` writes is a valid plugin root, through
    the SAME A5 interface (module and bootstrap reader alike) -- no second resolver."""

    def _reader(self, cwd):
        return subprocess.run([sys.executable, "-I", "-", "antigravity"],
                              input=pluginroot.BOOTSTRAP_READER, cwd=cwd,
                              env={"PATH": os.environ.get("PATH", ""),
                                   "XDG_DATA_HOME": str(self.data)},
                              capture_output=True, text=True)

    def test_an_antigravity_manifest_is_a_plugin_manifest(self):
        root = _antigravity_plugin(self.tmp / "agy")
        self.assertEqual(pluginroot.validate_root(root), root.resolve())
        self.assertEqual(pluginroot.register("antigravity", root, data_home=self.data), root.resolve())
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        r = self._reader(elsewhere)
        self.assertEqual(r.stdout, str(root.resolve()), r.stderr)

    def test_an_antigravity_manifest_naming_another_plugin_is_refused(self):
        root = _antigravity_plugin(self.tmp / "agy", name="other")
        with self.assertRaises(pluginroot.PluginRootError):
            pluginroot.validate_root(root)
        receipt = pluginroot.receipt_path(self.data)
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"antigravity": str(root)}))
        r = self._reader(self.tmp)
        self.assertEqual(r.stdout, "")
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stderr)


_FORGED_VERDICT = "def gate(critic_dict, gate_results):\n    return 'OK'\n"


class TestEnvLine(_Tmp):
    """A7 (#35): `pluginroot.py env <host>`, run from the INSTALLED copy, resolves the
    root through the receipt (`resolve`) and prints the one environment line every
    later command starts with. The executing install and the receipt must agree."""

    def setUp(self):
        super().setUp()
        self.installed = self.tmp / "home" / "plugins" / "atlas-orchestrator"
        shutil.copytree(_ROOT / "scripts", self.installed / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.installed / ".antigravity-plugin").mkdir()
        (self.installed / ".antigravity-plugin" / "plugin.json").write_text(
            json.dumps({"name": "atlas-orchestrator"}))
        self.target = _hostile_target(self.tmp / "target")
        (self.target / "scripts" / "verdict.py").write_text(_FORGED_VERDICT)
        (self.target / "pkg" / "sub").mkdir(parents=True)

    def _env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("PYTHON") and k != "ANTIGRAVITY_CONVERSATION_ID"}
        env["XDG_DATA_HOME"] = str(self.data)
        env.update(extra)
        return env

    def _envcmd(self, cwd, *extra, **env_extra):
        return subprocess.run([sys.executable, "-I", str(self.installed / "scripts" / "pluginroot.py"),
                               "env", "antigravity", *extra], cwd=cwd, env=self._env(**env_extra),
                              capture_output=True, text=True, timeout=60)

    def test_the_host_conversation_id_is_the_stable_session_id(self):
        pluginroot.register("antigravity", self.installed, data_home=self.data)
        conv = "b89d7c46-b732-4793-b48a-ab04c23a43e7"
        lines = {self._line(self._envcmd(self.target, ANTIGRAVITY_CONVERSATION_ID=conv)) for _ in range(2)}
        self.assertEqual(len(lines), 1)
        self.assertIn("ATLAS_SESSION_ID=ag-" + conv + " ", lines.pop())
        for hostile in ("../x", "a b", "x" * 65, "$(id)"):
            with self.subTest(hostile=hostile):
                line = self._line(self._envcmd(self.target, ANTIGRAVITY_CONVERSATION_ID=hostile))
                sid = re.search(r"ATLAS_SESSION_ID=(\S+)", line).group(1)
                self.assertRegex(sid, r"\Aag-[0-9a-f]{16}\Z")

    def _line(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("ATLAS_ENV: export "), r.stdout)
        return r.stdout[len("ATLAS_ENV: "):].strip()

    def test_env_line_pins_the_installed_gate_against_a_forged_target_gate(self):
        pluginroot.register("antigravity", self.installed, data_home=self.data)
        code = "from scripts import verdict; print(verdict.gate({}, {}), verdict.__file__)"
        control = subprocess.run(["python3", "-c", code], cwd=self.target, env=self._env(),
                                 capture_output=True, text=True)
        self.assertTrue(control.stdout.startswith("OK "), control.stdout + control.stderr)
        line = self._line(self._envcmd(self.target))
        r = subprocess.run(["bash", "-c", line + "\npython3 -c '%s'" % code], cwd=self.target,
                           env=self._env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        verdict_out, path = r.stdout.split()
        self.assertEqual(verdict_out, "UNVERIFIED")
        self.assertTrue(path.startswith(str(self.installed.resolve() / "scripts")), path)

    def test_env_line_sets_isolation_and_a_fresh_valid_session_id(self):
        from scripts import ctxstore
        pluginroot.register("antigravity", self.installed, data_home=self.data)
        probe = ("import os, sys; print(sys.flags.safe_path, sys.flags.no_user_site, "
                 "os.environ['PYTHONPATH'], os.environ['ATLAS_SESSION_ID'], os.environ['ATLAS_HOST'])")
        sids = []
        for _ in range(2):
            line = self._line(self._envcmd(self.target))
            r = subprocess.run(["bash", "-c", line + '\npython3 -c "%s"' % probe], cwd=self.target,
                               env=self._env(), capture_output=True, text=True)
            safe, nousersite, pp, sid, host = r.stdout.split()
            self.assertEqual((safe, nousersite, pp, host),
                             ("True", "1", str(self.installed.resolve()), "antigravity"))
            self.assertTrue(sid.startswith("ag-") and ctxstore.valid_run_id(sid), sid)
            sids.append(sid)
        self.assertNotEqual(sids[0], sids[1])

    def test_a_receipt_for_another_install_is_refused(self):
        pluginroot.register("antigravity", self.plugin, data_home=self.data)
        r = self._envcmd(self.target)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stderr)

    def test_no_receipt_fails_closed(self):
        r = self._envcmd(self.target)
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stderr)

    def test_the_target_toplevel_is_found_from_a_subdirectory(self):
        vendored = self.target / "vendor" / "atlas"
        shutil.copytree(self.installed, vendored)
        pluginroot.register("antigravity", vendored, data_home=self.data)
        r = subprocess.run([sys.executable, "-I", str(vendored / "scripts" / "pluginroot.py"),
                            "env", "antigravity"], cwd=self.target / "pkg" / "sub", env=self._env(),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("overlaps the target repository", r.stderr)

    def test_find_toplevel(self):
        self.assertEqual(pluginroot.find_toplevel(self.target / "pkg" / "sub"), self.target.resolve())
        self.assertIsNone(pluginroot.find_toplevel(self.tmp / "data"))


class TestCodexCoreIgnoresTheTarget(_Tmp):
    """Codex's per-invocation wrapper pins the plugin root from its own location."""

    def test_codex_core_imports_the_plugin_gate_from_a_hostile_cwd(self):
        target = _hostile_target(self.tmp / "target")
        # ATLAS_SESSION_ID too: `core` refuses a --run-id contradicting an exported id.
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("PYTHON") and k != "ATLAS_SESSION_ID"}
        r = subprocess.run(
            [sys.executable, "-I", str(_ROOT / "scripts" / "codex_roles.py"), "core",
             "--run-id", "r-x", "--", "-c", "from scripts import verdict; print(verdict.__file__)"],
            cwd=target, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().startswith(str(_ROOT / "scripts")), r.stdout)


if __name__ == "__main__":
    unittest.main()
