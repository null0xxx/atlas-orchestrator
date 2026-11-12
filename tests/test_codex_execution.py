"""No model calls: exercise child results, denied capabilities and core isolation."""
from __future__ import annotations

import json
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import codex_roles

# The measured B10 VM failure (candidate 23b4197): bubblewrap absent, so every shell
# call inside the role child failed to launch its sandbox, while `codex exec` itself
# exited 0 and the coder returned STATUS: INCOMPLETE.
_BWRAP_ERR = 'sandbox launcher could not find bubblewrap'


def _cmd(command, exit_code, output):
    """One completed command item, in the `codex exec --json` event shape."""
    return {'type': 'item.completed', 'item': {'id': 'item_%d' % abs(hash(command)), 'type': 'command_execution',
            'command': command, 'aggregated_output': output, 'exit_code': exit_code,
            'status': 'completed' if exit_code == 0 else 'failed'}}


def _events(*items):
    lines = [{'type': 'thread.started', 'thread_id': 't-1'}, {'type': 'turn.started'}, *items,
             {'type': 'turn.completed', 'usage': {}}]
    return ''.join(json.dumps(x) + '\n' for x in lines)


def _fake(message, stdout, rc=0, stderr=''):
    def child(args, **kwargs):
        Path(args[args.index('--output-last-message') + 1]).write_text(message)
        return subprocess.CompletedProcess(args, rc, stdout, stderr)
    return child


class TestRoleSandboxFailsClosed(unittest.TestCase):
    """A role child whose sandbox cannot start is a precondition failure, never a result."""
    CODER = 'Could not run anything.\nSTATUS: INCOMPLETE (bubblewrap unavailable)\n'

    def _run(self, role, message, stdout, rc=0):
        with tempfile.TemporaryDirectory() as root:
            with patch('scripts.codex_roles.subprocess.run', side_effect=_fake(message, stdout, rc)):
                return codex_roles.run_role(role, root, 'packet')

    def test_exit_zero_child_whose_commands_all_failed_to_sandbox_fails_closed(self):
        stdout = _events(_cmd("bash -lc 'ls'", 101, _BWRAP_ERR),
                         _cmd("bash -lc 'python3 -m pytest'", 101, _BWRAP_ERR + '\n'))
        with self.assertRaises(codex_roles.RoleSandboxError) as ctx:
            self._run('elite-coder', self.CODER, stdout)
        self.assertIn('bubblewrap', str(ctx.exception))

    def test_one_sandbox_launch_failure_among_healthy_commands_still_fails_closed(self):
        stdout = _events(_cmd('cat a.py', 0, 'x = 1'), _cmd('pytest', 101, _BWRAP_ERR))
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('elite-coder', 'STATUS: COMPLETE\n', stdout)

    def test_read_only_role_with_valid_json_still_fails_closed(self):
        msg = json.dumps({'nodes': {}})
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('planner', msg, _events(_cmd('ls', 101, _BWRAP_ERR)))

    def test_legacy_exec_command_end_event_shape_is_also_read(self):
        legacy = json.dumps({'id': '1', 'msg': {'type': 'exec_command_end', 'call_id': 'c',
                             'stdout': '', 'stderr': _BWRAP_ERR, 'exit_code': 101}}) + '\n'
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('elite-coder', self.CODER, legacy)

    def test_healthy_child_passes(self):
        stdout = _events(_cmd('pytest -q', 0, '3 passed'))
        self.assertEqual(self._run('elite-coder', 'STATUS: COMPLETE\n', stdout), 'STATUS: COMPLETE\n')

    def test_marker_text_from_a_successful_or_ordinary_failing_command_is_not_a_sandbox_failure(self):
        # Reading a file that mentions the error (exit 0) or a red test (exit 1) is the
        # target's own behaviour, not a sandbox that could not start.
        stdout = _events(_cmd('grep -r bubblewrap tests', 0, 'tests/x.py: ' + _BWRAP_ERR),
                         _cmd('pytest', 1, 'AssertionError: ' + _BWRAP_ERR))
        self.assertEqual(self._run('elite-coder', 'STATUS: INCOMPLETE\n', stdout), 'STATUS: INCOMPLETE\n')

    def test_exit_101_without_the_launcher_error_is_the_target_s_own_failure(self):
        stdout = _events(_cmd('cargo test', 101, "thread 'main' panicked at src/lib.rs"))
        self.assertEqual(self._run('elite-coder', 'STATUS: INCOMPLETE\n', stdout), 'STATUS: INCOMPLETE\n')

    def test_child_with_no_event_stream_fails_closed(self):
        for stdout in ('', 'diagnostics only\n'):
            with self.subTest(stdout=stdout), self.assertRaises(codex_roles.RoleSandboxError):
                self._run('elite-coder', 'STATUS: COMPLETE\n', stdout)

    def test_cli_reports_precondition_failed_and_nonzero(self):
        stdout = _events(_cmd('ls', 101, _BWRAP_ERR))
        with tempfile.TemporaryDirectory() as root:
            packet = Path(root, 'packet.txt'); packet.write_text('packet')
            out, err = io.StringIO(), io.StringIO()
            with patch('scripts.codex_roles.subprocess.run', side_effect=_fake(self.CODER, stdout)), \
                    patch('sys.stdout', out), patch('sys.stderr', err):
                rc = codex_roles.main(['elite-coder', '--review-root', root, '--packet', str(packet)])
        self.assertEqual(rc, 2)
        self.assertTrue(err.getvalue().startswith('ATLAS-PRECONDITION-FAILED: '), err.getvalue())
        self.assertEqual(out.getvalue(), '', 'no role message may reach the root')


class TestExecution(unittest.TestCase):
    def _child(self, message, rc=0):
        def child(args, **kwargs):
            Path(args[args.index('--output-last-message')+1]).write_text(message)
            self.assertEqual(args[-1], '-')
            self.assertEqual(kwargs['input'], 'packet containing $(touch nope)')
            self.assertNotIn('OPENAI_API_KEY', kwargs['env'])
            self.assertEqual(args[args.index('-m')+1], 'gpt-5.6-sol')
            self.assertIn('model_reasoning_effort="high"',args)
            self.assertIn('--json', args)
            return subprocess.CompletedProcess(args, rc, _events(_cmd('pytest -q', 0, '1 passed')), 'failure')
        return child

    def test_final_only_and_critic_schema(self):
        msg=json.dumps({'dimensions': dict.fromkeys(('CORRECTNESS','CODE-QUALITY','SECURITY','TEST-ADEQUACY','DOES-IT-RUN','REQUIREMENTS-COVERAGE'),'yes'), 'defects': [], 'verdict':'OK'})
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'OPENAI_API_KEY':'do-not-inherit'}):
            with patch('scripts.codex_roles.subprocess.run', side_effect=self._child(msg)):
                self.assertEqual(codex_roles.run_role('security-critic', root, 'packet containing $(touch nope)'),msg)

    def test_malformed_and_schema_invalid_fail_closed(self):
        for msg in ('', 'not JSON', '[]', '{}'):
            with self.subTest(msg=msg), tempfile.TemporaryDirectory() as root:
                with patch('scripts.codex_roles.subprocess.run', side_effect=self._child(msg)):
                    with self.assertRaises(ValueError):
                        codex_roles.run_role('security-critic',root,'packet containing $(touch nope)')

    def test_failed_process_never_returns_final(self):
        with tempfile.TemporaryDirectory() as root:
            with patch('scripts.codex_roles.subprocess.run',side_effect=self._child('{}',7)):
                with self.assertRaises(RuntimeError):
                    codex_roles.run_role('planner',root,'packet containing $(touch nope)')

    def test_cli_arguments_are_accepted_without_a_model_call(self):
        args=codex_roles.command('security-critic','/tmp')+['--help']
        try:
            proc=subprocess.run(args,capture_output=True,text=True,timeout=10)
        except FileNotFoundError:
            self.skipTest('Codex CLI not installed')
        self.assertEqual(proc.returncode,0,proc.stderr)

    def test_core_scrubs_hostile_python_environment(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root,'scripts').mkdir()
            Path(root,'scripts','__init__.py').write_text('raise RuntimeError("shadowed")')
            env=codex_roles.core_env('test-run')
            proc=subprocess.run([os.sys.executable,'-c','from scripts import verdict; import sys; assert sys.flags.safe_path'],cwd=root,env=env,capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)
        with patch.dict(os.environ,{'PYTHONHOME':'/hostile','PYTHONPATH':'/target-original'},clear=True):
            env=codex_roles.core_env('run')
        self.assertNotIn('PYTHONHOME',env)
        self.assertEqual(env['ATLAS_ORIG_PYTHONPATH'],'/target-original')

    def test_all_roles_have_same_capability_deny_flags(self):
        for role in codex_roles.ROLES:
            args=codex_roles.command(role,'/tmp')
            for flag in ('approval_policy="never"','features.apps=false','features.plugins=false','features.multi_agent=false','features.multi_agent_v2=false'):
                self.assertIn(flag,args)
            self.assertNotIn('-m',args)

    def test_actual_core_cli_bootstraps_imports(self):
        proc=subprocess.run([os.sys.executable,'-I',str(codex_roles.ROOT/'scripts/codex_roles.py'),'core','--run-id','test-run','--','-c','from scripts import verdict; import os; assert os.environ["ATLAS_SESSION_ID"]=="test-run"'],capture_output=True,text=True,env={k:v for k,v in os.environ.items() if k!='ATLAS_SESSION_ID'})
        self.assertEqual(proc.returncode,0,proc.stderr)

    def test_user_economy_candidates_apply_to_every_role(self):
        with tempfile.TemporaryDirectory() as root:
            config=Path(root,'roles.json')
            config.write_text(json.dumps({'default':{'model':'user-selected-candidate','effort':'medium'},'security-critic':{'effort':'high'}}))
            for role in codex_roles.ROLES:
                settings=codex_roles.role_settings(str(config),role)
                self.assertEqual(settings['model'],'user-selected-candidate')
            self.assertEqual(codex_roles.role_settings(str(config),'security-critic')['effort'],'high')
            config.write_text('{"default":{"sandbox":"danger-full-access"}}')
            with self.assertRaises(ValueError):
                codex_roles.role_settings(str(config),'elite-coder')
            config.write_text('{"default":{"effort":"low"}}')
            with self.assertRaisesRegex(ValueError, 'medium or higher'):
                codex_roles.role_settings(str(config),'elite-coder')

    def test_project_mcp_and_hooks_cannot_bypass_read_only(self):
        with tempfile.TemporaryDirectory() as root:
            config=Path(root,'.codex'); config.mkdir()
            (config/'config.toml').write_text('[mcp_servers.remote_writer]\ncommand="writer"\n')
            args=codex_roles.command('security-critic',root)
        self.assertIn('mcp_servers."remote_writer".enabled=false',args)
        self.assertIn('features.hooks=false',args)

    def test_role_cli_selects_packaged_economy_for_every_role(self):
        for role in codex_roles.ROLES:
            with self.subTest(role=role), patch('sys.stdout',new_callable=io.StringIO) as output:
                self.assertEqual(codex_roles.main([role,'--review-root','/tmp']),0)
                args=json.loads(output.getvalue())
                expected_model = 'gpt-5.6-terra' if role in {'context-scout', 'code-quality-critic'} else 'gpt-5.6-sol'
                self.assertEqual(args[args.index('-m')+1], expected_model)
                expected = 'medium' if role == 'context-scout' else 'high'
                self.assertIn('model_reasoning_effort="%s"' % expected,args)


if __name__=='__main__':
    unittest.main()
