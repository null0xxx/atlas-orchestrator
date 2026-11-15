"""Codex is a third thin adapter, never a reduced Atlas workflow."""
from __future__ import annotations
import pathlib
import unittest

ROOT=pathlib.Path(__file__).resolve().parents[1]
OC=ROOT/'runtimes'/'opencode'
CX=ROOT/'runtimes'/'codex'

class TestCodexRuntimeContract(unittest.TestCase):
 def test_grilling_comes_only_from_the_bundled_upstream_reference(self):
  # B9 (#48): the native grill-me/grilling overrides are gone from every host;
  # CLARIFY injects the pinned upstream grilling bytes through the contract.
  for host in ('codex','opencode','antigravity'):
   for name in ('grill-me','grilling'):
    self.assertFalse((ROOT/'runtimes'/host/'skill'/name).exists(),(host,name))
  for name in ('grill-me','grilling'):
   self.assertFalse((ROOT/'skills'/name).exists(),name)
  from scripts import activation_contract
  load=activation_contract.resolve_skill_load('grilling',dispatch_id='clarify-test')
  self.assertEqual((load['status'],load['path']),('LOADED','references/upstream-skills/grilling'))
 def test_all_canonical_roles_are_present_with_full_contracts(self):
  for source in sorted((OC/'agent').glob('*.md')):
   target=CX/'roles'/source.name
   self.assertTrue(target.is_file())
   text=target.read_text(encoding='utf-8')
   self.assertGreater(len(text),1500)
   self.assertIn('Codex exec runner',text)
   self.assertNotIn('opencode',text)
 def test_atlas_keeps_every_deterministic_program_block(self):
  # #60: the deterministic blocks are the steps of scripts/atlasrun.py -- one program for
  # every host -- so parity is which steps the binding runs, in which order, and that
  # each exists in the driver.
  from scripts import atlasrun
  from tests.test_atlasrun import skill_text, step_commands
  left=[s for s,_ in step_commands(skill_text('opencode'))]
  right=[s for s,_ in step_commands(skill_text('codex'))]
  self.assertEqual(left,right); self.assertGreater(len(right),10)
  for step,line in step_commands(skill_text('codex')):
   with self.subTest(step=step):
    self.assertIn(step,atlasrun.STEPS)
    self.assertIn('codex_roles.py" core --run-id "<run-id>" -- -m scripts.atlasrun '+step,line)
 def test_codex_binding_states_the_real_isolation_boundary(self):
  text=(CX/'skill/atlas/SKILL.md').read_text(encoding='utf-8')
  self.assertIn('codex_roles.py',text); self.assertIn('never native spawn',text)
  self.assertNotIn('git rev-parse --show-toplevel',text)
  self.assertNotIn('auto-loaded',text)
  self.assertNotIn('600000',text)
  self.assertIn('write_stdin',text)
 def test_grilling_is_before_triage_in_all_host_adapters(self):
  for p in (ROOT/'skills/atlas/SKILL.md',OC/'skill/atlas/SKILL.md',CX/'skill/atlas/SKILL.md'):
   text=p.read_text(encoding='utf-8')
   self.assertLess(text.index('from scripts import ctxstore, grilling_state'),text.index('### TRIAGED'))
   self.assertIn('triage_ready',text)
   self.assertIn('confirm(state, user_confirmed=True)',text)
   self.assertIn('record_round(state, frontier_ids, answer_strings)',text)
   self.assertIn('grilling_state.dump(state)',text)
   self.assertNotIn('Never re-ask',text)
   self.assertNotIn('Else (packet fully specified)',text)
