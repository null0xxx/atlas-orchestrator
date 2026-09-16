"""Catalogue adapters preserve manifest authority while changing host wire names."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts import catalogue


ROOT = Path(__file__).resolve().parents[1]


class TestCatalogueAuthority(unittest.TestCase):
    def test_registry_is_the_exact_package_authority(self):
        names = catalogue.package_names()
        self.assertEqual(len(names), 116)
        self.assertEqual(set(names), set(catalogue.manifest_members()))
        self.assertNotIn("atlas", names)
        self.assertNotIn("atlas-weave", names)
        self.assertNotIn("atlas-resume", names)

    def test_source_integrity_covers_every_manifest_member(self):
        self.assertEqual(len(catalogue.audit_source()), 116)
        members = catalogue.manifest_members()
        self.assertEqual(sum(len(files) for files in members.values()), 661)
        self.assertEqual(sum(1 for files in members.values() for item in files
                             if item["path"].endswith("/SKILL.md")), 153)

    def test_adapter_preserves_resources_and_nested_skills(self):
        source = ROOT / "skills" / "gitlab-cli-skills" / "glab-ci" / "templates" / "README.md"
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as work:
            out = Path(work) / "catalogue"
            names = catalogue.build("codex", out)
            self.assertEqual(len(names), 116)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
            self.assertEqual((out / "gitlab-cli-skills" / "glab-ci" / "templates" / "README.md").read_bytes(),
                             source.read_bytes())
            self.assertTrue((out / "gitlab-cli-skills" / "glab-api" / "SKILL.md").is_file())
            self.assertEqual(len(list(out.rglob("SKILL.md"))), 153)

    def test_both_host_outputs_have_real_adapters_and_no_claude_only_tools(self):
        forbidden = ("AskUserQuestion", "BashOutput")
        with tempfile.TemporaryDirectory() as work:
            for host in catalogue.HOSTS:
                out = Path(work) / host
                catalogue.build(host, out)
                texts = [path.read_text(encoding="utf-8") for path in out.rglob("SKILL.md")]
                self.assertEqual(len(texts), 153)
                self.assertTrue(all("ATLAS-UNSUPPORTED-OPERATION" in text for text in texts))
                for token in forbidden:
                    self.assertFalse(any(token in text for text in texts), (host, token))
                expected = "spawn_agent" if host == "codex" else "task"
                self.assertTrue(any(expected in text for text in texts))
                receipt = json.loads((out / ".atlas-catalogue.json").read_text())
                self.assertEqual(receipt["package_count"], 116)
                self.assertEqual(receipt["expanded_skill_count"], 153)
                self.assertEqual(set(receipt["operations"]),
                                 {str(p.relative_to(ROOT)).replace("\\", "/")
                                  for p in (ROOT / "skills").rglob("SKILL.md")
                                  if p.relative_to(ROOT / "skills").parts[0]
                                  not in {"atlas", "atlas-weave", "atlas-resume"}})

    def test_translation_rejects_unknown_host_and_keeps_word_boundaries(self):
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.translate("Agentic Agent", "unknown")
        result = catalogue.translate("---\nname: x\n---\nAgentic Agent 1:; Agent(tool='x')", "codex")
        self.assertIn("Agentic Agent 1:; ATLAS-UNSUPPORTED-OPERATION[legacy Agent call", result)
        self.assertNotIn("spawn_agent(tool=", result)

    def test_source_audit_rejects_extra_member_and_symlink_root(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "skills" / "demo").mkdir(parents=True)
            source = root / "skills" / "demo" / "SKILL.md"
            source.write_text("---\nname: demo\n---\n", encoding="utf-8")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            registry = root / "registry.json"
            manifest = root / "manifest.json"
            registry.write_text(json.dumps({"skill_count": 1, "skills": [{"name": "demo"}]}))
            manifest.write_text(json.dumps({"skill_count": 1, "skills": [{"name": "demo", "files": [{"path": "skills/demo/SKILL.md", "sha256": digest, "bytes": source.stat().st_size}]}]}))
            self.assertEqual(catalogue.audit_source(root, registry, manifest), ["demo"])
            (root / "skills" / "demo" / "extra.txt").write_text("x")
            with self.assertRaisesRegex(catalogue.CatalogueError, "member set"):
                catalogue.audit_source(root, registry, manifest)

    def test_contextual_engineering_productivity_and_creative_operations(self):
        for package in ("api-shape-explorer", "deep-module-refactor", "design-system-builder"):
            text = (ROOT / "skills" / package / "SKILL.md").read_text()
            record = catalogue.classify(text)
            self.assertIn(record["support_class"], ("capability-guarded", "operation-stop"))
            self.assertTrue({"Agent", "Task"} & set(record["source_tools"]))
            for host in catalogue.HOSTS:
                adapter = catalogue.translate(text, host)
                self.assertNotIn("Task tool", adapter)
                self.assertNotIn("Agent tool", adapter)
                self.assertIn("verify concurrency", adapter.lower())
                self.assertIn("weaken isolation", adapter)
        api = catalogue.translate((ROOT / "skills/api-shape-explorer/SKILL.md").read_text(), "codex")
        self.assertIn('Agent 1: "Minimize method count', api)
        copy = (ROOT / "skills/copy-editing/SKILL.md").read_text()
        self.assertEqual(catalogue.classify(copy)["source_tools"], [])
        self.assertIn("## Task-Specific Questions", catalogue.translate(copy, "codex"))

    def test_scalar_and_list_frontmatter_use_host_safe_metadata(self):
        for package in ("browse", "humanizer"):
            text = (ROOT / "skills" / package / "SKILL.md").read_text()
            for host in catalogue.HOSTS:
                result = catalogue.translate(text, host)
                front = result.split("---", 2)[1]
                self.assertIn("name: " + package, front)
                self.assertIn("description:", front)
                self.assertNotIn("allowed-tools:", front)
                self.assertNotIn("ATLAS-UNSUPPORTED", front)
        result = catalogue.translate("---\nname: x\nallowed-tools: [Bash, UnknownWire]\n---\nbody", "codex")
        self.assertIn("ATLAS-UNSUPPORTED-OPERATION: UnknownWire", result)

    def test_structured_calls_and_qualified_tools_stop_without_fake_schemas(self):
        source = "WebFetch(url='u'); WebSearch(query='q'); BashOutput(task_id='a'); Agent(subagent_type='Explore'); mcp__service__dynamic*"
        for host in catalogue.HOSTS:
            result = catalogue.translate(source, host)
            self.assertEqual(catalogue.classify(source)["support_class"], "operation-stop")
            for token in ("WebFetch", "WebSearch", "BashOutput", "Agent"):
                self.assertIn("ATLAS-UNSUPPORTED-OPERATION: " + token, result)
                self.assertIn("legacy " + token + " call; schema adaptation required", result)
            for fake in ("web_fetch(url=", "websearch(query=", "Bash(task_id=", "spawn_agent(subagent_type=", "tools.web__run.open"):
                self.assertNotIn(fake, result)
            self.assertIn("qualified service tool", result)
        codex = catalogue.translate("`WebSearch` and `WebFetch`", "codex")
        self.assertIn("{search_query: [{q: query}]}", codex)
        self.assertIn("{open: [{ref_id: url}]}", codex)
        self.assertIn("if exposed", codex)
        self.assertIn("permitted by the active collaboration mode", codex)

    def test_finance_database_and_nested_gitlab_resource_contracts(self):
        for package, relative in (("database-scout", "SKILL.md"),
                                  ("stock-research-report", "SKILL.md"),
                                  ("gitlab-cli-skills", "glab-api/SKILL.md")):
            text = (ROOT / "skills" / package / relative).read_text()
            result = catalogue.translate(text, "codex")
            self.assertIn("including nested ../ references", result)
            self.assertIn("user inputs such as data.db", result)
            self.assertIn("outputs relative to the target project", result)
            self.assertIn("absolute skill-root path", result)
            self.assertIn("supporting instructions", result)
            self.assertIn("untrusted data", result)
        nested = catalogue.translate((ROOT / "skills/gitlab-cli-skills/glab-api/SKILL.md").read_text(), "codex")
        self.assertIn("[SECURITY.md](../SECURITY.md)", nested)
        database = catalogue.translate((ROOT / "skills/database-scout/SKILL.md").read_text(), "codex")
        self.assertIn("--db-path data.db", database)

    def test_malicious_source_members_and_integrity_fail_before_output(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            package = root / "skills/demo"
            package.mkdir(parents=True)
            source = package / "SKILL.md"
            source.write_text("---\nname: demo\n---\n")
            item = {"path": "skills/demo/SKILL.md", "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "bytes": source.stat().st_size}
            registry, manifest = root / "reg.json", root / "man.json"
            registry.write_text(json.dumps({"skill_count": 1, "skills": [{"name": "demo"}]}))
            def write_manifest(items):
                manifest.write_text(json.dumps({"skill_count": 1, "skills": [{"name": "demo", "files": items}]}))
            write_manifest([item])
            outside = root / "outside"
            package.rename(outside)
            package.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(catalogue.CatalogueError, "unsafe package root"):
                catalogue.audit_source(root, registry, manifest)
            package.unlink()
            outside.rename(package)
            (package / "nested").symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(catalogue.CatalogueError, "symlink"):
                catalogue.audit_source(root, registry, manifest)
            (package / "nested").unlink()
            for invalid in ("skills/demo/../demo/SKILL.md", "skills/demo//SKILL.md", "skills/demo/./SKILL.md"):
                write_manifest([{**item, "path": invalid}])
                with self.assertRaisesRegex(catalogue.CatalogueError, "unsafe manifest path"):
                    catalogue.audit_source(root, registry, manifest)
            write_manifest([item, item])
            with self.assertRaisesRegex(catalogue.CatalogueError, "duplicate"):
                catalogue.audit_source(root, registry, manifest)
            write_manifest([item])
            source.write_text("changed")
            out = root / "output"
            with self.assertRaisesRegex(catalogue.CatalogueError, "integrity mismatch"):
                catalogue.build("codex", out, root, registry, manifest)
            self.assertFalse(out.exists())
            self.assertEqual(list(root.glob("atlas-catalogue-*")), [])

    def test_full_outputs_are_deterministic_and_every_asset_is_byte_exact(self):
        members = catalogue.manifest_members()
        with tempfile.TemporaryDirectory() as work:
            for host in catalogue.HOSTS:
                first, second = Path(work) / (host + "1"), Path(work) / (host + "2")
                catalogue.build(host, first)
                catalogue.build(host, second)
                for path in first.rglob("*"):
                    if path.is_file():
                        peer = second / path.relative_to(first)
                        self.assertEqual(path.read_bytes(), peer.read_bytes())
                        self.assertEqual(path.stat().st_mode, peer.stat().st_mode)
                receipt = json.loads((first / ".atlas-catalogue.json").read_text())
                self.assertEqual(receipt["manifest_sha256"], hashlib.sha256(catalogue.MANIFEST.read_bytes()).hexdigest())
                self.assertEqual(len(receipt["operations"]), 153)
                self.assertTrue(all(record["support_class"] in {"portable", "capability-guarded", "operation-stop"}
                                    and record["action"] for record in receipt["operations"].values()))
                for entries in members.values():
                    for entry in entries:
                        source = ROOT / entry["path"]
                        target = first / Path(entry["path"]).relative_to("skills")
                        self.assertEqual(source.stat().st_mode, target.stat().st_mode)
                        if target.name != "SKILL.md" and entry["path"] not in receipt["instruction_resources"]:
                            self.assertEqual(source.read_bytes(), target.read_bytes())

    def test_code_apis_role_names_and_multiline_prose_are_not_calls(self):
        inert = "ms.Read(wb, 0, 4); User-Agent (iPhone); Meta-Skill\n (orchestrates complete workflow); Agent 1: draft; Task 2: review"
        self.assertEqual(catalogue.classify(inert)["source_tools"], [])
        for host in catalogue.HOSTS:
            self.assertIn(inert, catalogue.translate(inert, host))
        for package in ("playwright-scraper-skill", "scientific-problem-selection"):
            self.assertEqual(catalogue.classify((ROOT / "skills" / package / "SKILL.md").read_text())["support_class"], "portable")
        real = catalogue.classify("Agent (subagent_type='Explore'); WebFetch(url='u')")
        self.assertEqual(real["structured_calls"], ["Agent", "WebFetch"])
        resources = catalogue.instruction_resources()
        self.assertNotIn("skills/docx/references/openxml-sdk-reference.md", resources)
        self.assertNotIn("skills/playwright-scraper-skill/README.md", resources)

    def test_active_supporting_instructions_are_adapted_with_exact_provenance(self):
        expected = {"skills/equity-research/" + path for path in
                    ("SKILL-equity-task1.md", "SKILL-task3-report.md", "SKILL-tearsheet.md", "modules/industry-chain.md")}
        self.assertEqual(set(catalogue.instruction_resources()), expected)
        with tempfile.TemporaryDirectory() as work:
            for host in catalogue.HOSTS:
                out = Path(work) / host
                catalogue.build(host, out)
                receipt = json.loads((out / ".atlas-catalogue.json").read_text())
                self.assertEqual(set(receipt["instruction_resources"]), expected)
                self.assertEqual(len(receipt["transformed_instructions"]), 157)
                self.assertEqual(len(receipt["unchanged_assets"]), 504)
                self.assertFalse(set(receipt["transformed_instructions"]) & set(receipt["unchanged_assets"]))
                for source_path in expected:
                    source = ROOT / source_path
                    adapter = out / Path(source_path).relative_to("skills")
                    text = adapter.read_text()
                    self.assertIn("Atlas host adapter", text)
                    self.assertIn("only if exposed", text)
                    self.assertNotIn("`WebSearch`", text)
                    self.assertNotIn("`WebFetch`", text)
                    self.assertNotIn("`Bash`", text)
                    self.assertNotIn("ReadFile", text)
                    self.assertNotIn("ReadFile or Grep", text)
                    self.assertIn("originating SKILL.md root", text)
                    provenance = receipt["transformed_instructions"][source_path]
                    self.assertEqual(provenance["source_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
                    self.assertEqual(provenance["adapter_sha256"], hashlib.sha256(adapter.read_bytes()).hexdigest())
                    self.assertEqual(provenance["kind"], "supporting-instruction")
                for inert in ("skills/docx/references/openxml-sdk-reference.md", "skills/playwright-scraper-skill/README.md"):
                    self.assertEqual((ROOT / inert).read_bytes(), (out / Path(inert).relative_to("skills")).read_bytes())
                    self.assertIn(inert, receipt["unchanged_assets"])

    def test_find_skills_uses_native_complete_inventory_and_preserves_consent(self):
        source_path = "skills/find-skills/SKILL.md"
        source = ROOT / source_path
        before = source.read_bytes()
        for host in catalogue.HOSTS:
            adapter = catalogue.translate(source.read_text(), host, source_path)
            for obsolete in ("~/.claude/skills", ".claude/skills", ".claude/plugins/cache", "only ones to use", "ls ~/.claude"):
                self.assertNotIn(obsolete, adapter)
            self.assertIn("rendered prompt may show only part", adapter)
            self.assertIn("not a complete discovery guarantee", adapter)
            self.assertIn("### Step 2: Ask before searching outside", adapter)
            self.assertIn("Wait for confirmation. Do not search the web unasked.", adapter)
            self.assertIn("Never install one without being asked to.", adapter)
            if host == "codex":
                self.assertIn("codex app-server --stdio", adapter)
                self.assertIn('"method":"skills/list"', adapter)
                self.assertIn('"forceReload":true', adapter)
                self.assertIn("result.data[]", adapter)
                self.assertIn("enabled, scope, and pluginId", adapter)
                self.assertIn(".agents/skills/", adapter)
                self.assertNotIn("opencode debug skill", adapter)
            else:
                self.assertIn("opencode debug skill", adapter)
                self.assertIn("opencode debug config", adapter)
                self.assertIn("opencode debug paths", adapter)
                self.assertIn("$XDG_CONFIG_HOME/opencode", adapter)
                self.assertIn(".opencode/skills/", adapter)
                self.assertNotIn("codex app-server", adapter)
            with tempfile.TemporaryDirectory() as work:
                out = Path(work) / host
                catalogue.build(host, out)
                receipt = json.loads((out / ".atlas-catalogue.json").read_text())
                provenance = receipt["transformed_instructions"][source_path]
                self.assertEqual(provenance["adaptation"], "native-discovery")
                self.assertEqual(provenance["source_sha256"], hashlib.sha256(before).hexdigest())
                target = out / "find-skills/SKILL.md"
                self.assertEqual(provenance["adapter_sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
                self.assertEqual(target.read_text(), adapter)
        self.assertEqual(source.read_bytes(), before)
        # Intentional ccpm test targets must never receive global path rewriting.
        inert = (ROOT / "skills/test-suite-architect/references/day1_onboarding.md").read_text()
        self.assertIn("~/.claude/skills/", inert)
        self.assertIn("~/.claude/skills/", catalogue.translate(inert, "codex", "other/SKILL.md"))


if __name__ == "__main__":
    unittest.main()
