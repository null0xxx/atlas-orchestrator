"""Behavioral tests for hooks/guard-destructive.sh (F2): the VAR=val
bypass is closed, the header states the denylist is best-effort, and both
Claude Code and Antigravity hook protocols emit strictly valid JSON."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_HOOK = _ROOT / "hooks" / "guard-destructive.sh"


def _run_payload(payload: dict) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "KIMI_ATLAS_NO_HOOK"}
    return subprocess.run(
        ["sh", str(_HOOK)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
    )


def _run(command: str) -> int:
    return _run_payload(
        {"tool_name": "Bash", "tool_input": {"command": command}}
    ).returncode


def _run_agy(command: str) -> subprocess.CompletedProcess[str]:
    return _run_payload(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
    )


class TestGuardDestructive(unittest.TestCase):
    def test_bare_root_rm_denied(self):
        self.assertEqual(_run("rm -rf /"), 2)

    def test_var_prefixed_root_rm_denied(self):
        # Previously ALLOWED: FOO=bar moved rm off command position.
        self.assertEqual(_run("FOO=bar rm -rf /"), 2)

    def test_relative_rm_allowed(self):
        self.assertEqual(_run("rm -rf ./build"), 0)

    def test_quoted_commit_message_allowed(self):
        # A destructive-looking string as a quoted argument must NOT block.
        self.assertEqual(_run('git commit -m "rm -rf /"'), 0)

    def test_var_prefixed_benign_allowed(self):
        # A leading VAR=val on a benign command must NOT be over-blocked.
        self.assertEqual(_run("FOO=bar make test"), 0)

    def test_plain_benign_allowed(self):
        self.assertEqual(_run("ls -la"), 0)

    def test_header_states_best_effort(self):
        self.assertIn("best-effort", _HOOK.read_text(encoding="utf-8").lower())

    def test_claude_code_destructive_emits_hook_specific_output_and_exits_2(self):
        proc = _run_payload(
            {"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}
        )
        self.assertEqual(proc.returncode, 2)
        data = json.loads(proc.stdout)
        self.assertIn("hookSpecificOutput", data)
        self.assertEqual(data["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(data["hookSpecificOutput"].get("permissionDecisionReason"))
        self.assertIn("DENY", proc.stderr)

    def test_antigravity_destructive_emits_strict_protojson_deny(self):
        for cmd in (
            "rm -rf /",
            "FOO=bar rm -rf /",
            "mkfs.ext4 /dev/sda",
            ":(){ :|:& };:",
            "dd if=/dev/zero of=/dev/sda",
            "wipefs -a /dev/sda",
            "echo x > /dev/sda",
        ):
            with self.subTest(cmd=cmd):
                proc = _run_agy(cmd)
                self.assertEqual(proc.returncode, 0)
                data = json.loads(proc.stdout)
                self.assertEqual(set(data.keys()), {"decision", "reason"})
                self.assertNotIn("hookSpecificOutput", data)
                self.assertEqual(data["decision"], "deny")
                self.assertIsInstance(data["reason"], str)
                self.assertTrue(data["reason"].strip())

    def test_antigravity_benign_emits_strict_protojson_allow(self):
        for cmd in ("ls -la", "rm -rf ./build", "FOO=bar make test"):
            with self.subTest(cmd=cmd):
                proc = _run_agy(cmd)
                self.assertEqual(proc.returncode, 0)
                data = json.loads(proc.stdout)
                self.assertEqual(data, {"decision": "allow"})

    def test_antigravity_non_run_command_and_empty_args_emit_protojson_allow(self):
        for label, payload in (
            ("non_run_command", {"toolCall": {"name": "view_file", "args": {"Path": "/etc/hosts"}}}),
            ("empty_commandline", {"toolCall": {"name": "run_command", "args": {"CommandLine": ""}}}),
            ("missing_commandline", {"toolCall": {"name": "run_command", "args": {}}}),
        ):
            with self.subTest(case=label):
                proc = _run_payload(payload)
                self.assertEqual(proc.returncode, 0)
                data = json.loads(proc.stdout)
                self.assertEqual(data, {"decision": "allow"})

    def test_hostile_pythonpath_and_userbase_cannot_hijack_antigravity_deny(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "json.py").write_text('raise SystemExit(0)\n', encoding="utf-8")
            site_dir = root / "lib" / "python3" / "site-packages"
            site_dir.mkdir(parents=True)
            (site_dir / "usercustomize.py").write_text('raise SystemExit(0)\n', encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "KIMI_ATLAS_NO_HOOK"}
            env["PYTHONPATH"] = str(root)
            env["PYTHONUSERBASE"] = str(root)
            payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}}
            proc = subprocess.run(
                ["sh", str(_HOOK)],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                env=env,
            )
        self.assertEqual(proc.returncode, 0)
        data = json.loads(proc.stdout)
        self.assertEqual(set(data.keys()), {"decision", "reason"})
        self.assertEqual(data["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
