"""Real local Git, temporary host homes, fake native host CLI."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts import atlasctl

class TestAtlasCtl(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.base=Path(self.tmp.name)
  self.home=self.base/'home'; self.home.mkdir()
  self.repo=self.base/'upstream'; self.repo.mkdir()
  self.git('init','-q','-b','main'); self.git('config','user.email','fixture@example.invalid'); self.git('config','user.name','Fixture')
  for runtime in ('codex','opencode'):
   for skill in atlasctl.SKILLS:
    p=self.repo/'runtimes'/runtime/'skill'/skill/'SKILL.md'; p.parent.mkdir(parents=True); p.write_text('fixture')
  p=self.repo/'runtimes/opencode/agent/elite-coder.md'; p.parent.mkdir(parents=True); p.write_text('role')
  for rel,text in (('scripts/__init__.py',''),('scripts/verdict.py','# fixture gate\n'),('.claude-plugin/plugin.json',json.dumps({'name':'atlas-orchestrator'}))):
   p=self.repo/rel; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(text)
  self.commit('initial')
  self.checkout=Path(atlasctl.paths(self.home)['checkout'])
  self.repo_patch=mock.patch.object(atlasctl,'REPO',str(self.repo)); self.repo_patch.start()
  self.commands=[]
  self.host_patch=mock.patch.object(atlasctl,'_host_run',side_effect=lambda args,home:self.commands.append(args)); self.host_patch.start()
  # Never reach a real host CLI for queries either (A10: `agy plugin list --json`).
  self.output_patch=mock.patch.object(atlasctl,'_host_output',side_effect=AssertionError('real host query')); self.output_patch.start()
 def tearDown(self):
  self.output_patch.stop(); self.host_patch.stop(); self.repo_patch.stop(); self.tmp.cleanup()
 def git(self,*args):
  return subprocess.check_output(['git','-C',str(self.repo),*args],text=True,stderr=subprocess.DEVNULL).strip()
 def commit(self,message):
  self.git('add','.'); self.git('commit','-qm',message); return self.git('rev-parse','HEAD')
 def head(self): return subprocess.check_output(['git','-C',str(self.checkout),'rev-parse','HEAD'],text=True).strip()
 def test_plan_is_read_only(self):
  plan=atlasctl.plan(self.home,'main'); self.assertFalse(plan['mutates']); self.assertEqual(set(plan['hosts']),{'codex','claude','opencode'}); self.assertFalse(self.checkout.exists())
  self.assertEqual(plan['source']['state'],'verified'); self.assertEqual(plan['source']['opencode_skill_links'],3); self.assertEqual(plan['source']['skills'],sorted(atlasctl.SKILLS))
  self.assertEqual(len(plan['hosts']['opencode']['links']),4)
  self.assertEqual(plan['deployment']['state'],'ready'); self.assertEqual(plan['hosts']['opencode']['link_state'],'ready')
 def test_plan_uses_requested_target_not_managed_checkout(self):
  old=atlasctl.apply(self.home,'main')['current']
  old_role=self.repo/'runtimes'/'opencode'/'agent'/'elite-coder.md'; replacement=old_role.with_name('planner.md')
  old_role.rename(replacement)
  new=self.commit('rename planned role')
  plan=atlasctl.plan(self.home,'main')
  self.assertEqual(plan['source']['revision'],new); self.assertEqual(self.head(),old)
  links={Path(item['source']).name for item in plan['hosts']['opencode']['links']}
  self.assertIn('planner.md',links); self.assertNotIn('elite-coder.md',links)
 def test_plan_defers_instead_of_listing_native_subset_when_target_is_unavailable(self):
  plan=atlasctl.plan(self.home,'does-not-exist')
  self.assertEqual(plan['source']['state'],'deferred'); self.assertEqual(plan['source']['opencode_skill_links'],'unknown')
  self.assertEqual(plan['hosts']['opencode']['links'],[]); self.assertEqual(plan['hosts']['opencode']['link_state'],'deferred')
  self.assertFalse(self.checkout.exists())
 def test_plan_reports_user_conflicts_without_claiming_readiness(self):
  destination=self.home/'.config/opencode/skills/atlas'; destination.parent.mkdir(parents=True); destination.write_text('user')
  plan=atlasctl.plan(self.home,'main')
  self.assertEqual(plan['source']['state'],'verified'); self.assertEqual(plan['deployment']['state'],'blocked')
  self.assertIn(str(destination),plan['deployment']['conflicts']); self.assertEqual(plan['hosts']['opencode']['link_state'],'blocked')
  self.assertFalse(self.checkout.exists())
 def test_plan_uses_update_commands_when_an_install_receipt_exists(self):
  atlasctl.apply(self.home,'main')
  plan=atlasctl.plan(self.home,'main')
  self.assertIn(['claude','plugin','update',atlasctl.PLUGIN],plan['hosts']['claude']['commands'])
 def test_local_repository_and_host_subset_are_explicit(self):
  plan=atlasctl.plan(self.home,'main',str(self.repo),('codex','opencode'))
  self.assertEqual(plan['repository'],str(self.repo)); self.assertEqual(set(plan['hosts']),{'codex','opencode'})
  result=atlasctl.apply(self.home,'main',str(self.repo),('opencode',))
  self.assertTrue(result['current'])
  self.assertEqual(self.commands,[])
  self.assertTrue((self.home/'.config/opencode/skills/atlas').is_symlink())
  roots=sorted(p.name for p in (self.home/'.config/opencode/skills').iterdir()); self.assertEqual(roots,sorted(atlasctl.SKILLS))
  self.assertFalse((self.home/'.codex/skills/atlas').exists())
 def test_initial_clone_discovers_agents_and_updates_remote_main(self):
  first=atlasctl.apply(self.home,'main')
  self.assertTrue((self.home/'.config/opencode/agent/elite-coder.md').is_symlink())
  self.assertIn(['codex','plugin','marketplace','add',str(self.checkout)],self.commands)
  self.assertIn(['codex','plugin','add',atlasctl.PLUGIN],self.commands)
  runtime_dir=self.home/'.config/opencode/skills'
  # B9 (#48): exactly the three Atlas skills, never the retired grilling overrides.
  self.assertEqual(sorted(p.name for p in runtime_dir.iterdir()),sorted(atlasctl.SKILLS))
  for skill in atlasctl.SKILLS:
   self.assertTrue((runtime_dir/skill).is_symlink())
  # B10 fix: Codex gets its skills from the native plugin only, never from links.
  self.assertFalse((self.home/'.codex/skills').exists())
  (self.repo/'new.txt').write_text('updated'); new=self.commit('update')
  second=atlasctl.apply(self.home,'main')
  self.assertEqual(second['current'],new); self.assertEqual(second['previous'],first['current'])
  self.assertIn(['claude','plugin','update',atlasctl.PLUGIN],self.commands)
  rolled=atlasctl.rollback(self.home); self.assertEqual(rolled['current'],first['current']); self.assertEqual(self.head(),first['current'])
 def test_existing_user_skill_is_never_replaced(self):
  p=self.home/'.config/opencode/skills/atlas'; p.parent.mkdir(parents=True); p.write_text('user')
  with self.assertRaisesRegex(ValueError,'overwrite'): atlasctl.apply(self.home,'main')
  self.assertEqual(p.read_text(),'user'); self.assertEqual(self.commands,[])
 def test_a_same_named_codex_user_skill_is_neither_replaced_nor_a_conflict(self):
  # B10 fix: Atlas links nothing into ~/.codex/skills, so the user's own `atlas`
  # there is not in the way; it is kept byte-identical and the plugin is installed.
  p=self.home/'.codex/skills/atlas/SKILL.md'; p.parent.mkdir(parents=True); p.write_text('user')
  atlasctl.apply(self.home,'main',hosts=('codex',))
  self.assertEqual(p.read_text(),'user'); self.assertFalse(p.parent.is_symlink())
  self.assertIn(['codex','plugin','add',atlasctl.PLUGIN],self.commands)
 def test_existing_legacy_atlas_native_link_is_adopted_without_rewrite(self):
  legacy=self.base/'old-atlas'/'runtimes'/'opencode'/'skill'/'atlas'; legacy.mkdir(parents=True)
  (legacy/'SKILL.md').write_text('legacy')
  destination=self.home/'.config'/'opencode'/'skills'/'atlas'; destination.parent.mkdir(parents=True)
  destination.symlink_to(legacy,target_is_directory=True)
  atlasctl.apply(self.home,'main')
  self.assertTrue(destination.is_symlink())
  self.assertEqual(destination.resolve(),legacy.resolve())
 def test_symlinked_host_parent_is_refused_before_checkout_mutation(self):
  outside=self.base/'outside'; outside.mkdir()
  target=self.home/'.config'; target.symlink_to(outside,target_is_directory=True)
  with self.assertRaisesRegex(ValueError,'unowned parent'):
   atlasctl.apply(self.home,'main')
  self.assertFalse(self.checkout.exists())
 def test_symlinked_managed_root_and_bad_initial_ref_leave_no_checkout(self):
  outside=self.base/'outside'; outside.mkdir()
  (self.home/'.local').symlink_to(outside,target_is_directory=True)
  with self.assertRaisesRegex(ValueError,'managed path'):
   atlasctl.apply(self.home,'main')
  self.assertFalse(self.checkout.exists())
  (self.home/'.local').unlink()
  with self.assertRaises(subprocess.CalledProcessError):
   atlasctl.apply(self.home,'does-not-exist')
  self.assertFalse(self.checkout.exists())
  self.assertTrue(atlasctl.apply(self.home,'main')['current'])
 def test_failed_update_restores_git_state_links_and_host_registry(self):
  atlasctl.apply(self.home,'main'); old=self.head()
  state=Path(atlasctl.paths(self.home)['state']); original=state.read_bytes()
  settings=self.home/'.claude/settings.json'; settings.parent.mkdir(); settings.write_text('user settings')
  codex_config=self.home/'.codex/config.toml'; codex_config.parent.mkdir(exist_ok=True); codex_config.write_text('user codex config')
  p=self.repo/'runtimes/opencode/agent/security-critic.md'; p.write_text('new role'); self.commit('new role')
  def failure(args,home):
   self.assertEqual(json.loads(state.read_text())['status'],'installing')
   settings.write_text('cli mutation'); codex_config.write_text('mutated codex registry'); raise subprocess.CalledProcessError(1,args)
  with mock.patch.object(atlasctl,'_host_run',side_effect=failure):
   with self.assertRaises(subprocess.CalledProcessError): atlasctl.apply(self.home,'main')
  self.assertEqual(self.head(),old); self.assertEqual(state.read_bytes(),original); self.assertEqual(settings.read_text(),'user settings')
  self.assertEqual(codex_config.read_text(),'user codex config')
  self.assertFalse((self.home/'.config/opencode/agent/security-critic.md').is_symlink())
 def test_partial_link_failure_restores_already_created_links(self):
  real=Path.symlink_to; counter=[0]
  def fail(path,target,**kwargs):
   counter[0]+=1
   if counter[0]==2: raise OSError('fixture link failure')
   return real(path,target,**kwargs)
  with mock.patch.object(Path,'symlink_to',fail):
   with self.assertRaises(OSError): atlasctl.apply(self.home,'main')
  self.assertFalse((self.home/'.codex/skills/atlas').is_symlink())
  self.assertFalse(Path(atlasctl.paths(self.home)['state']).exists())
 def test_rollback_refuses_dirty_checkout_and_forged_path(self):
  atlasctl.apply(self.home,'main'); (self.repo/'new.txt').write_text('new'); self.commit('next'); atlasctl.apply(self.home,'main')
  (self.checkout/'user.txt').write_text('preserve')
  with self.assertRaisesRegex(ValueError,'dirty'): atlasctl.rollback(self.home)
  self.assertEqual((self.checkout/'user.txt').read_text(),'preserve')
  state=Path(atlasctl.paths(self.home)['state']); value=json.loads(state.read_text()); value['checkout']=str(self.repo); state.write_text(json.dumps(value))
  with self.assertRaisesRegex(ValueError,'outside'): atlasctl.rollback(self.home)
 def test_host_cli_uses_selected_home(self):
  self.host_patch.stop()
  with mock.patch.object(atlasctl.subprocess,'run') as run: atlasctl._host_run(['claude','plugin','install','fixture'],self.home)
  self.assertEqual(run.call_args.kwargs['env']['CLAUDE_CONFIG_DIR'],str(self.home/'.claude'))
  self.assertFalse((self.home/'.codex').exists())
  with mock.patch.object(atlasctl.subprocess,'run') as run: atlasctl._host_run(['codex','plugin','add','fixture'],self.home)
  self.assertEqual(run.call_args.kwargs['env']['CODEX_HOME'],str(self.home/'.codex'))
  # Codex refuses a CODEX_HOME that does not exist; no Atlas link creates it any more.
  self.assertTrue((self.home/'.codex').is_dir())
  self.host_patch.start()
 def test_state_write_is_atomic_on_replace_failure(self):
  state=self.base/'install.json'; state.write_text('old')
  with mock.patch.object(atlasctl.os,'replace',side_effect=OSError('disk failure')):
   with self.assertRaises(OSError): atlasctl._write_json(state,{'new':True})
  self.assertEqual(state.read_text(),'old')
 def test_failed_rollback_restores_current_and_host_settings(self):
  atlasctl.apply(self.home,'main')
  p=self.repo/'runtimes/opencode/agent/new-role.md'; p.write_text('new'); self.commit('next')
  atlasctl.apply(self.home,'main'); current=self.head()
  state=Path(atlasctl.paths(self.home)['state']); original=state.read_bytes()
  settings=self.home/'.claude/settings.json'; settings.parent.mkdir(); settings.write_text('preserve')
  def fail(args,home):
   settings.write_text('mutation'); raise subprocess.CalledProcessError(1,args)
  with mock.patch.object(atlasctl,'_host_run',side_effect=fail):
   with self.assertRaises(subprocess.CalledProcessError): atlasctl.rollback(self.home)
  self.assertEqual(self.head(),current); self.assertEqual(state.read_bytes(),original); self.assertEqual(settings.read_text(),'preserve')
  link=self.home/'.config/opencode/agent/new-role.md'; self.assertTrue(link.is_symlink())
  atlasctl.rollback(self.home); self.assertFalse(link.is_symlink())
 def test_stable_tracks_release_tags_and_cli_default_is_stable(self):
  release=self.git('rev-parse','HEAD'); self.git('tag','v1.0.0')
  (self.repo/'unreleased.txt').write_text('development'); self.commit('unreleased')
  result=atlasctl.apply(self.home,'stable'); self.assertEqual(result['current'],release)
  with mock.patch.object(atlasctl,'plan',return_value={}) as plan, mock.patch.object(atlasctl.sys.stdout,'write'):
   atlasctl.main(['plan','--home',str(self.home)]); self.assertEqual(plan.call_args.args[1],'stable')
   atlasctl.main(['plan','--home',str(self.home),'--channel','development']); self.assertEqual(plan.call_args.args[1],'main')
 def test_cli_forwards_local_repository_and_hosts(self):
  with mock.patch.object(atlasctl,'plan',return_value={}) as plan, mock.patch.object(atlasctl.sys.stdout,'write'):
   atlasctl.main(['plan','--home',str(self.home),'--repo',str(self.repo),'--ref','main','--hosts','codex','opencode'])
  self.assertEqual(plan.call_args.args,(self.home,'main',str(self.repo),('codex','opencode')))
 def test_native_codex_registration_failure_restores_config_and_new_links(self):
  config=self.home/'.codex/config.toml'; config.parent.mkdir(); config.write_text('user-owned config')
  def native(args,home):
   if args[0]=='codex':
    config.write_text('partial marketplace registration')
    if args[1:3]==['plugin','add']: raise subprocess.CalledProcessError(1,args)
  with mock.patch.object(atlasctl,'_host_run',side_effect=native):
   with self.assertRaises(subprocess.CalledProcessError):atlasctl.apply(self.home,'main')
  self.assertEqual(config.read_text(),'user-owned config')
  self.assertFalse((self.home/'.codex/skills/atlas').is_symlink())
  self.assertFalse(Path(atlasctl.paths(self.home)['state']).exists())
 def test_antigravity_plan_global_and_workspace(self):
  workspace = self.base / 'workspace'; workspace.mkdir()
  plan = atlasctl.plan(self.home, 'main', hosts=('antigravity',), workspace=workspace)
  links = plan['hosts']['antigravity']['links']
  # A10 (#38): the global plugin is a native `agy plugin install`, not a link.
  self.assertEqual([item['destination'] for item in links],
                   [str(workspace / '.agents' / 'plugins' / 'atlas-orchestrator')])
  native = plan['hosts']['antigravity']['native']
  self.assertEqual(native['destination'], str(self.home / '.gemini' / 'config' / 'plugins' / 'atlas-orchestrator'))
  self.assertEqual(native['action'], 'install')
  self.assertEqual(native['command'], ['agy', 'plugin', 'install', str(self.checkout / 'dist' / 'antigravity')])
 def test_antigravity_apply_without_a_bundle_creates_nothing(self):
  workspace = self.base / 'workspace'; workspace.mkdir()
  with self.assertRaises(ValueError):
   atlasctl.apply(self.home, 'main', hosts=('antigravity',), workspace=workspace)
  global_dest = self.home / '.gemini' / 'config' / 'plugins' / 'atlas-orchestrator'
  ws_link = workspace / '.agents' / 'plugins' / 'atlas-orchestrator'
  self.assertFalse(global_dest.exists() or global_dest.is_symlink())
  self.assertFalse(ws_link.exists() or ws_link.is_symlink())
  self.assertEqual(self.commands, [])
 def test_cli_forwards_antigravity_and_workspace(self):
  workspace = self.base / 'workspace'; workspace.mkdir()
  with mock.patch.object(atlasctl, 'plan', return_value={}) as plan, mock.patch.object(atlasctl.sys.stdout, 'write'):
   atlasctl.main(['plan', '--home', str(self.home), '--hosts', 'agy', '--workspace', str(workspace)])
  self.assertEqual(plan.call_args.args, (self.home, 'stable', str(self.repo), ('agy',)))
  self.assertEqual(plan.call_args.kwargs, {'workspace': workspace})
 def test_opencode_apply_registers_the_trusted_plugin_root(self):
  atlasctl.apply(self.home,'main',str(self.repo),('opencode',))
  receipt=self.home/'.local/share/atlas-orchestrator/plugin-roots.json'
  self.assertEqual(json.loads(receipt.read_text())['opencode'],str(self.checkout.resolve()))
 def test_codex_only_apply_writes_no_opencode_receipt(self):
  atlasctl.apply(self.home,'main',str(self.repo),('codex',))
  self.assertFalse((self.home/'.local/share/atlas-orchestrator/plugin-roots.json').exists())
 def test_a_failed_apply_restores_the_previous_receipt(self):
  receipt=self.home/'.local/share/atlas-orchestrator/plugin-roots.json'
  receipt.parent.mkdir(parents=True); receipt.write_text('{"antigravity": "/elsewhere"}')
  with mock.patch.object(atlasctl,'_install_links',side_effect=RuntimeError('boom')):
   with self.assertRaises(RuntimeError): atlasctl.apply(self.home,'main',str(self.repo),('opencode',))
  self.assertEqual(receipt.read_text(),'{"antigravity": "/elsewhere"}')
 def test_real_home_receipt_follows_xdg_data_home(self):
  xdg=self.base/'xdg'
  with mock.patch.object(atlasctl.Path,'home',return_value=self.home), mock.patch.dict('os.environ',{'XDG_DATA_HOME':str(xdg),'HOME':str(self.home)}):
   atlasctl.apply(self.home,'main',str(self.repo),('opencode',))
  self.assertEqual(json.loads((xdg/'atlas-orchestrator/plugin-roots.json').read_text())['opencode'],str(self.checkout.resolve()))
  self.assertFalse((self.home/'.local/share/atlas-orchestrator/plugin-roots.json').exists())

