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


class TestExecution(unittest.TestCase):
    def _child(self, message, rc=0):
        def child(args, **kwargs):
            Path(args[args.index('--output-last-message')+1]).write_text(message)
            self.assertEqual(args[-1], '-')
            self.assertEqual(kwargs['input'], 'packet containing $(touch nope)')
            self.assertNotIn('OPENAI_API_KEY', kwargs['env'])
            self.assertEqual(args[args.index('-m')+1], 'gpt-5.6-sol')
            self.assertIn('model_reasoning_effort="high"',args)
            return subprocess.CompletedProcess(args, rc, 'diagnostics only', 'failure')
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
