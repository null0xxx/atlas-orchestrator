"""Codex manifest points at native and generated, host-safe skill roots."""
from __future__ import annotations
import json
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class TestCodexPackaging(unittest.TestCase):
 def test_manifest_selects_generated_catalogue_without_source_collisions(self):
  m=json.loads((ROOT/'.codex-plugin/plugin.json').read_text())
  self.assertEqual(m['name'],'atlas-orchestrator')
  paths=m['skills']; self.assertIsInstance(paths,list)
  self.assertEqual(paths[0],'./runtimes/codex/skill/')
  overlay=sorted(p.name for p in (ROOT/'runtimes/codex/skill').iterdir() if p.is_dir())
  catalogue=ROOT/'runtimes/codex/catalogue'
  generated=sorted(p.name for p in catalogue.iterdir() if p.is_dir())
  registry=json.loads((ROOT/'references/skill-registry.json').read_text())
  self.assertEqual(len(overlay),5)
  native={'atlas','atlas-weave','atlas-resume','grill-me','grilling'}
  self.assertEqual(len(generated),registry['skill_count'])
  self.assertEqual(set(generated),{entry['name'] for entry in registry['skills']})
  manifest_generated={Path(path.rstrip('/')).name for path in paths[1:]}
  self.assertEqual(manifest_generated,set(generated)-{'grill-me','grilling'})
  self.assertEqual(set(overlay)&set(generated),{'grill-me','grilling'})
  self.assertEqual(set(overlay),native)
  self.assertEqual(len(list(catalogue.rglob('SKILL.md'))),153)
  for rel in paths: self.assertTrue((ROOT/rel).is_dir(),rel)
 def test_marketplace_selects_plugin_root(self):
  m=json.loads((ROOT/'.agents/plugins/marketplace.json').read_text());e=m['plugins'][0]
  self.assertEqual((e['name'],e['source']),('atlas-orchestrator',{'source':'local','path':'.'}))
