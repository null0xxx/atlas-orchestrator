"""Codex manifest paths replace default skill discovery in Codex 0.154."""
from __future__ import annotations
import json
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class TestCodexPackaging(unittest.TestCase):
 def test_manifest_is_complete_overlay_without_root_collisions(self):
  m=json.loads((ROOT/'.codex-plugin/plugin.json').read_text())
  self.assertEqual(m['name'],'atlas-orchestrator')
  paths=m['skills']; self.assertIsInstance(paths,list)
  overlay=sorted(p.name for p in (ROOT/'runtimes/codex/skill').iterdir() if p.is_dir())
  root=sorted(p.name for p in (ROOT/'skills').iterdir() if p.is_dir())
  self.assertEqual(paths[0],'./runtimes/codex/skill/')
  selected=overlay+[Path(x.rstrip('/')).name for x in paths[1:]]
  self.assertEqual(len(selected),len(set(selected)))
  self.assertEqual(set(selected),set(root))
  for rel in paths: self.assertTrue((ROOT/rel).is_dir(),rel)
 def test_marketplace_selects_plugin_root(self):
  m=json.loads((ROOT/'.agents/plugins/marketplace.json').read_text());e=m['plugins'][0]
  self.assertEqual((e['name'],e['source']),('atlas-orchestrator',{'source':'local','path':'.'}))
