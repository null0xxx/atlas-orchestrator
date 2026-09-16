import copy
import json
import unittest
from scripts import grilling_state as g

def node(question, deps=(), kind='decision'):
 return {'question':question,'recommendation':'recommended answer','prerequisites':list(deps),'kind':kind}

class TestGrillingState(unittest.TestCase):
 def tree(self):
  return g.set_tree(g.begin(),{'billing':node('Billing?'), 'model':node('Which model?', ['billing']), 'portable':node('Portable?')})
 def test_full_frontier_rounds_and_explicit_confirmation_roundtrip(self):
  s=self.tree(); self.assertEqual(s['frontier'],['billing','portable'])
  resumed=g.load(g.dump(s)); self.assertEqual(resumed,s)
  s=g.record_round(resumed,s['frontier'],['subscription','yes']); self.assertEqual(s['frontier'],['model'])
  s=g.record_round(s,['model'],['economy']); self.assertFalse(g.triage_ready(s))
  with self.assertRaises(ValueError):g.confirm(s)
  s=g.confirm(s,user_confirmed=True); self.assertTrue(g.triage_ready(g.load(g.dump(s))))
 def test_empty_tree_and_erased_frontier_cannot_confirm(self):
  with self.assertRaises(ValueError):g.confirm(g.begin(),user_confirmed=True)
  s=self.tree()
  for frontier in ([],['billing'],['model']):
   with self.subTest(frontier=frontier), self.assertRaises(ValueError):g.set_frontier(s,frontier)
  with self.assertRaises(ValueError):g.record_round(s,['billing'],['subscription'])
 def test_pending_fact_blocks_only_downstream_branch(self):
  s=g.set_tree(g.begin(),{'cache':node('Discover available models',kind='fact'),'model':node('Model?', ['cache']), 'portable':node('Portable?')})
  self.assertEqual(s['frontier'],['portable'])
  s=g.record_round(s,['portable'],['yes']); self.assertEqual(s['frontier'],[])
  with self.assertRaises(ValueError):g.confirm(s,user_confirmed=True)
  s=g.settle_fact(s,'cache','local cache evidence'); self.assertEqual(s['frontier'],['model'])
  s=g.record_round(s,['model'],['available model']); self.assertTrue(g.triage_ready(g.confirm(s,user_confirmed=True)))
 def test_new_branch_invalidates_confirmation_and_preserves_settled_decisions(self):
  s=g.set_tree(g.begin(),{'a':node('A?')}); s=g.confirm(g.record_round(s,['a'],['yes']),user_confirmed=True)
  tree=copy.deepcopy(s['tree']); tree['b']=node('B?',['a']); s=g.set_tree(s,tree)
  self.assertFalse(g.triage_ready(s)); self.assertEqual(s['frontier'],['b'])
  with self.assertRaises(ValueError):g.set_tree(s,{'b':node('B?')})
 def test_malformed_cycles_forged_confirmation_and_answers_rejected(self):
  for tree in ({'a':node('A?',['missing'])},{'a':node('A?',['a'])},{'a':{}}):
   with self.subTest(tree=tree),self.assertRaises(ValueError):g.set_tree(g.begin(),tree)
  s=self.tree(); s['confirmed']=True
  with self.assertRaises(ValueError):g.load(json.dumps(s))
  s=self.tree(); s['answers']['billing']='invented'; s['frontier']=['model','portable']
  with self.assertRaises(ValueError):g.dump(s)
 def test_untrusted_text_roundtrips_only_as_data(self):
  text="quotes '\" and $(command)\nuser answer"; s=g.set_tree(g.begin(),{'a':node(text)})
  s=g.record_round(s,['a'],[text]); self.assertEqual(g.load(g.dump(s))['answers']['a'],text)
 def test_clear_task_ready_and_cannot_hide_interview(self):
  self.assertTrue(g.triage_ready(g.begin(True)))
  with self.assertRaises(ValueError):g.set_tree(g.begin(True),{'a':node('A?')})
