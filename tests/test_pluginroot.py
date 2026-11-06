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


class TestOpenCodeBootstrapIgnoresTheTarget(_Tmp):
    """Execute the OpenCode skill's own bootstrap lines from a hostile target cwd."""

    def _bootstrap(self):
        text = _OPENCODE_SKILL.read_text(encoding="utf-8")
        m = re.search(r"```\n(export ATLAS_PLUGIN_ROOT=.*?)\n```", text, re.S)
        self.assertIsNotNone(m, "bootstrap block not found")
        return m.group(1)

    def _run(self, cwd, data_home):
        script = self._bootstrap() + (
            '\npython3 -c "from scripts import verdict; print(verdict.ORIGIN)"\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["XDG_DATA_HOME"] = str(data_home)
        return subprocess.run(["bash", "-c", script], cwd=cwd, env=env,
                              capture_output=True, text=True)

    def test_the_bootstrap_never_reads_the_target(self):
        self.assertNotIn("git rev-parse --show-toplevel", self._bootstrap())

    def test_a_hostile_target_cannot_become_the_plugin_root(self):
        target = _hostile_target(self.tmp / "target")
        pluginroot.register("opencode", self.plugin, data_home=self.data)
        r = self._run(target, self.data)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip().splitlines()[-1], "plugin")

    def test_a_missing_receipt_fails_closed_from_a_hostile_target(self):
        target = _hostile_target(self.tmp / "target")
        r = self._run(target, self.data)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ATLAS-PRECONDITION-FAILED", r.stdout + r.stderr)
        self.assertNotIn("target", r.stdout.strip().splitlines()[-1:] or [""])


class TestCodexCoreIgnoresTheTarget(_Tmp):
    """Codex's per-invocation wrapper pins the plugin root from its own location."""

    def test_codex_core_imports_the_plugin_gate_from_a_hostile_cwd(self):
        target = _hostile_target(self.tmp / "target")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        r = subprocess.run(
            [sys.executable, "-I", str(_ROOT / "scripts" / "codex_roles.py"), "core",
             "--run-id", "r-x", "--", "-c", "from scripts import verdict; print(verdict.__file__)"],
            cwd=target, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().startswith(str(_ROOT / "scripts")), r.stdout)


if __name__ == "__main__":
    unittest.main()
