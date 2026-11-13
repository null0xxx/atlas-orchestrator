"""Codex manifest points at the three native Atlas skills and nothing else (B9, #48)."""
from __future__ import annotations
import json
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class TestCodexPackaging(unittest.TestCase):
 def test_manifest_selects_only_the_three_native_skills(self):
  m=json.loads((ROOT/'.codex-plugin/plugin.json').read_text())
  self.assertEqual(m['name'],'atlas-orchestrator')
  self.assertEqual(m['skills'],['./runtimes/codex/skill/'])
  overlay=sorted(p.name for p in (ROOT/'runtimes/codex/skill').iterdir() if p.is_dir())
  self.assertEqual(overlay,['atlas','atlas-resume','atlas-weave'])
  for name in overlay: self.assertTrue((ROOT/'runtimes/codex/skill'/name/'SKILL.md').is_file(),name)
  # The generated catalogue tree the manifest used to enumerate is gone.
  self.assertFalse((ROOT/'runtimes/codex/catalogue').exists())
 def test_marketplace_selects_plugin_root(self):
  m=json.loads((ROOT/'.agents/plugins/marketplace.json').read_text());e=m['plugins'][0]
  self.assertEqual((e['name'],e['source']),('atlas-orchestrator',{'source':'local','path':'.'}))
