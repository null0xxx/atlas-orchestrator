from __future__ import annotations
import json
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import codex_roles

class TestCodexRoles(unittest.TestCase):
    def test_read_only_critic_is_os_sandboxed_and_has_no_nesting(self):
        cmd=codex_roles.command("security-critic", "/tmp/review")
        self.assertIn("read-only",cmd); self.assertIn("agents.enabled=false",cmd)
        self.assertIn("features.plugins=false",cmd); self.assertIn("--ignore-user-config",cmd)
    def test_coder_is_workspace_write(self): self.assertIn("workspace-write", codex_roles.command("elite-coder","/tmp/review"))
    def test_model_and_effort_are_optional_user_choices(self):
        cmd=codex_roles.command("elite-coder","/tmp/r","model-x","high")
        self.assertEqual(cmd[cmd.index("-m")+1],"model-x"); self.assertIn('model_reasoning_effort="high"',cmd)
    def test_unknown_role_fails_closed(self):
        with self.assertRaises(ValueError): codex_roles.command("invented","/tmp/r")
    def test_effort_below_medium_is_rejected(self):
        for effort in ("none", "minimal", "low"):
            with self.subTest(effort=effort), self.assertRaisesRegex(ValueError, "medium or higher"):
                codex_roles.command("elite-coder", "/tmp/r", effort=effort)
