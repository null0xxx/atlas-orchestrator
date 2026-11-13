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

# B10 VM failure (candidate 23b4197): every shell call inside every role child failed to
# start its sandbox, `codex exec` itself exited 0, and the coder returned STATUS:
# INCOMPLETE. The event SHAPE below is the measured `codex exec --json` stream
# (item.completed / command_execution / exit_code / aggregated_output). The failure TEXT is
# NOT measured from a child: these are failure strings the codex 0.166.0 binary carries.
_SANDBOX_ERRORS = (
    'failed to exec bundled bubblewrap /opt/codex/bwrap: No such file or directory',
    'failed to exec system bubblewrap /usr/bin/bwrap: Permission denied',
    'codex-linux-sandbox executable not found',
    'missing codex-linux-sandbox executable path',
    'bwrap: setting up uid map: Permission denied',
)
_BWRAP_ERR = _SANDBOX_ERRORS[0]
#: The binary's warning cluster: printed before the sandbox is used, never a failure.
_FALLBACK_WARNING = 'could not find bubblewrap on PATH; will use the bundled bubblewrap'
_USERNS_WARNING = "Codex's Linux sandbox uses bubblewrap and needs access to create user namespaces."


def _cmd(command, exit_code, output):
    """One completed command item, in the `codex exec --json` event shape."""
    return {'type': 'item.completed', 'item': {'id': 'cmd_%d' % abs(hash((command, output))),
            'type': 'command_execution', 'command': command, 'aggregated_output': output,
            'exit_code': exit_code, 'status': 'completed' if exit_code == 0 else 'failed'}}


_SEQ = iter(range(10 ** 6))


def _patch(path, status):
    """One completed file_change item (`apply_patch`) in the MEASURED schema: only id,
    type, status and changes[{kind, path}] with an absolute path -- no error text."""
    return {'type': 'item.completed', 'item': {'id': 'item_%d' % next(_SEQ), 'type': 'file_change',
            'changes': [{'kind': 'update', 'path': path}], 'status': status}}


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
    PLAN = json.dumps({'nodes': {}})

    def _run(self, role, message, stdout, rc=0, stderr=''):
        with tempfile.TemporaryDirectory() as root:
            with patch('scripts.codex_roles.subprocess.run',
                       side_effect=_fake(message, stdout, rc, stderr)):
                return codex_roles.run_role(role, root, 'packet')

    def test_exit_zero_child_whose_commands_all_failed_to_sandbox_fails_closed(self):
        stdout = _events(_cmd("bash -lc 'ls'", 101, _BWRAP_ERR),
                         _cmd("bash -lc 'python3 -m pytest'", 101, _BWRAP_ERR + '\n'))
        with self.assertRaises(codex_roles.RoleSandboxError) as ctx:
            self._run('elite-coder', self.CODER, stdout)
        self.assertIn('bubblewrap', str(ctx.exception))

    def test_every_binary_sandbox_failure_phrase_fails_closed_on_any_nonzero_exit(self):
        for text in _SANDBOX_ERRORS:
            for rc in (1, 101, 127):
                with self.subTest(text=text, rc=rc), self.assertRaises(codex_roles.RoleSandboxError):
                    self._run('elite-coder', self.CODER, _events(_cmd('ls', rc, text)))

    def test_one_sandbox_launch_failure_among_healthy_commands_still_fails_closed(self):
        stdout = _events(_cmd('cat a.py', 0, 'x = 1'), _cmd('pytest', 1, _SANDBOX_ERRORS[3]))
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('elite-coder', 'STATUS: COMPLETE\n', stdout)

    def test_read_only_role_with_valid_json_still_fails_closed(self):
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('planner', self.PLAN, _events(_cmd('ls', 1, _SANDBOX_ERRORS[2])))

    def test_legacy_exec_command_end_event_shape_is_also_read(self):
        legacy = json.dumps({'id': '1', 'msg': {'type': 'exec_command_end', 'call_id': 'c',
                             'stdout': '', 'stderr': _BWRAP_ERR, 'exit_code': 101}}) + '\n'
        with self.assertRaises(codex_roles.RoleSandboxError):
            self._run('elite-coder', self.CODER, legacy)

    def test_healthy_child_passes(self):
        stdout = _events(_cmd('pytest -q', 0, '3 passed'), _patch('/work/proj/calc.py', 'completed'))
        self.assertEqual(self._run('elite-coder', 'STATUS: COMPLETE\n', stdout), 'STATUS: COMPLETE\n')

    def test_fallback_warning_and_text_read_by_a_successful_command_are_not_failures(self):
        # The binary's "could not find bubblewrap on PATH" is a warning followed by the
        # bundled bubblewrap; and a role that greps a file quoting a failure exits 0.
        stdout = _events(_cmd('ls', 0, _FALLBACK_WARNING + '\nREADME.md'),
                         _cmd('grep -r bubblewrap tests', 0, 'tests/x.py: ' + _BWRAP_ERR))
        self.assertEqual(self._run('elite-coder', 'STATUS: INCOMPLETE\n', stdout), 'STATUS: INCOMPLETE\n')

    def test_ordinary_nonzero_exits_are_the_target_s_own_failures(self):
        # cargo exits 101 when a test fails -- including inside a crate named
        # codex-linux-sandbox -- and a red suite exits 1; neither names a sandbox failure.
        stdout = _events(_cmd('cargo test -p codex-linux-sandbox', 101,
                              "thread 'main' panicked at codex-linux-sandbox/src/lib.rs\n"
                              "test result: FAILED"),
                         _cmd('pytest', 1, 'AssertionError: 2 != 3'))
        self.assertEqual(self._run('elite-coder', 'STATUS: INCOMPLETE\n', stdout), 'STATUS: INCOMPLETE\n')

    def test_coder_whose_every_tool_item_failed_fails_closed(self):
        # The measured coder: "the workspace rejected writes to both scoped files" -- no
        # command event names the sandbox, a file_change carries no error text, and
        # nothing it tried succeeded.
        stdout = _events(_patch('/work/proj/calc.py', 'failed'),
                         _patch('/work/proj/test_calc.py', 'failed'))
        with self.assertRaises(codex_roles.RoleSandboxError) as ctx:
            self._run('elite-coder', self.CODER, stdout)
        self.assertIn('every tool call', str(ctx.exception))

    def test_one_failed_patch_that_is_retried_is_not_a_precondition(self):
        stdout = _events(_patch('/work/proj/calc.py', 'failed'), _patch('/work/proj/calc.py', 'completed'))
        self.assertEqual(self._run('elite-coder', 'STATUS: COMPLETE\n', stdout), 'STATUS: COMPLETE\n')

    def test_failed_patch_under_a_sandbox_path_is_never_matched_by_its_path(self):
        # Re-review reproduction: a path containing "sandbox" aborted a healthy coder
        # whose first patch failed and whose retry succeeded. Paths are never searched.
        for path in ('/home/u/sandbox/proj/calc.py', '/work/proj/tests/test_sandbox.py',
                     '/srv/bwrap: Permission denied/x.py'):
            stdout = _events(_patch(path, 'failed'), _patch(path, 'completed'))
            for role, message in (('elite-coder', 'STATUS: COMPLETE\n'), ('planner', self.PLAN)):
                with self.subTest(path=path, role=role):
                    self.assertEqual(self._run(role, message, stdout), message)

    def test_userns_warning_before_an_honest_red_test_is_not_a_failure(self):
        # Conservative choice: the binary's user-namespace text sits in its warning
        # cluster, so a warning printed before a red suite must never abort the run.
        stdout = _events(_cmd('pytest', 1, _USERNS_WARNING + '\nFAILED test_calc.py::test_add'),
                         _cmd('cat calc.py', 0, 'x = 1'))
        self.assertEqual(self._run('elite-coder', 'STATUS: INCOMPLETE\n', stdout), 'STATUS: INCOMPLETE\n')

    def test_read_only_role_whose_every_command_failed_is_not_a_precondition(self):
        # `rg` with no match exits 1 and a red suite exits 1: a read-only role may
        # legitimately see only failures; its result is still schema-gated.
        stdout = _events(_cmd('rg TODO', 1, ''), _cmd('pytest', 1, 'FAILED test_x'))
        self.assertEqual(self._run('planner', self.PLAN, stdout), self.PLAN)

    def test_child_with_no_event_stream_fails_closed(self):
        for stdout in ('', 'diagnostics only\n'):
            with self.subTest(stdout=stdout), self.assertRaises(codex_roles.RoleSandboxError):
                self._run('elite-coder', 'STATUS: COMPLETE\n', stdout)

    def test_ordinary_launch_error_stays_a_failed_role_with_its_stderr(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run('elite-coder', '', '', rc=1, stderr='error: unknown model gpt-x')
        self.assertNotIsInstance(ctx.exception, codex_roles.RoleSandboxError)
        self.assertIn('unknown model gpt-x', str(ctx.exception))
        with tempfile.TemporaryDirectory() as root:
            packet = Path(root, 'packet.txt'); packet.write_text('packet')
            err = io.StringIO()
            with patch('scripts.codex_roles.subprocess.run',
                       side_effect=_fake('', '', 1, 'error: unknown model gpt-x')), \
                    patch('sys.stdout', io.StringIO()), patch('sys.stderr', err):
                rc = codex_roles.main(['elite-coder', '--review-root', root, '--packet', str(packet)])
        self.assertEqual(rc, 1)
        self.assertTrue(err.getvalue().startswith('ATLAS-CODEX-ROLE-FAILED: '), err.getvalue())
        self.assertIn('unknown model gpt-x', err.getvalue())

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
