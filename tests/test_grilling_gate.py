import json
import tempfile
import unittest
from scripts import ctxstore, grilling_state as g
from tests.test_ctxstore import _PACKET
from tests.test_grilling_state import node

class TestGrillingFreezeGate(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.base=self.tmp.name; self.run='grilling'
  ctxstore.init_run(self.base,self.run,_PACKET)
 def tearDown(self): self.tmp.cleanup()
 def persist(self, resolution):
  ctxstore.advance(self.base,self.run,'CLARIFY',updates={'clarify_resolution':resolution})
 def test_unconfirmed_resume_blocks_freeze_without_mutating_ledger(self):
  s=g.set_tree(g.begin(),{'a':node('User decision?')}); self.persist(g.dump(s))
  before=ctxstore.get_state(self.base,self.run)
  with self.assertRaises(ValueError):ctxstore.advance(self.base,self.run,'TRIAGED')
  self.assertEqual(ctxstore.get_state(self.base,self.run),before)
  with self.assertRaises(ValueError):ctxstore.advance(self.base,self.run,'TRIAGED',updates={'clarify_resolution':''})
  with self.assertRaises(ValueError):self.persist(g.dump(g.begin(True)))
  s=g.record_round(g.load(before['clarify_resolution']),['a'],['yes'])
  self.persist(g.dump(s))
  with self.assertRaises(ValueError):ctxstore.advance(self.base,self.run,'TRIAGED')
  self.persist(g.dump(g.confirm(s,user_confirmed=True)))
  self.assertTrue(ctxstore.packet_is_frozen(ctxstore.advance(self.base,self.run,'TRIAGED')))
 def test_unknown_malformed_and_nonstring_structured_resolution_fail_closed(self):
  for raw in ('{"version":2}', '{broken', '[]', {}, {'version':1}):
   with self.subTest(raw=raw):
    self.persist(raw)
    with self.assertRaises(ValueError):ctxstore.advance(self.base,self.run,'TRIAGED')
 def test_clear_and_legacy_runs_preserve_existing_behavior(self):
  self.persist('legacy explicit assumptions')
  self.assertTrue(ctxstore.packet_is_frozen(ctxstore.advance(self.base,self.run,'TRIAGED')))
