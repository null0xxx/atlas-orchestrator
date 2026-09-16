"""Strict native inventory contracts, with real local artifact paths and no models."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import runtime_discovery as discovery


class TestRuntimeDiscovery(unittest.TestCase):
    def fixture(self, host):
        identities = discovery.expected_identities(host=host)
        if host == "codex":
            skills = [{"name": "atlas-orchestrator:" + name,
                       "pluginId": "atlas-orchestrator@atlas-orchestrator",
                       "path": str(discovery.ROOT / path), "enabled": True,
                       "scope": "user", "description": "native fixture"}
                      for name, path in identities.items()]
            return {"id": 2, "result": {"data": [{"cwd": str(discovery.ROOT), "errors": [], "skills": skills}]}}
        return [{"name": name, "location": str(discovery.ROOT / path)} for name, path in identities.items()]

    def records(self, value, host):
        return value["result"]["data"][0]["skills"] if host == "codex" else value

    def test_expected_host_inventory_is_156_with_37_nested(self):
        for host in ("codex", "opencode"):
            identities = discovery.expected_identities(host=host)
            self.assertEqual(len(identities), 156)
            for native in discovery.NATIVE:
                self.assertEqual(identities[native], Path("runtimes") / host / "skill" / native / "SKILL.md")
            value = self.fixture(host)
            if host == "codex":
                self.records(value, host).append({"name": "unrelated", "pluginId": None})
            else:
                value.append({"name": "unrelated", "location": "<built-in>"})
            report = discovery.validate_inventory(value, host)
            self.assertEqual(report["entries"], 156)
            self.assertEqual(report["nested"], 37)
            self.assertEqual(report["native"], sorted(discovery.NATIVE))

    def test_missing_or_extra_name_fails(self):
        names = discovery.expected_names()
        names.remove("code-mentor")
        with self.assertRaisesRegex(ValueError, "missing"):
            discovery.validate_names(names)
        value = self.fixture("codex")
        record = dict(self.records(value, "codex")[0], name="atlas-orchestrator:unregistered")
        self.records(value, "codex").append(record)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            discovery.validate_inventory(value, "codex")

    def test_disabled_duplicate_parser_errors_and_missing_records_fail(self):
        for host in ("codex", "opencode"):
            value = self.fixture(host)
            self.records(value, host)[0]["enabled"] = False
            with self.assertRaisesRegex(ValueError, "disabled"):
                discovery.validate_inventory(value, host)
            value = self.fixture(host)
            self.records(value, host).append(dict(self.records(value, host)[0]))
            with self.assertRaisesRegex(ValueError, "duplicate skill"):
                discovery.validate_inventory(value, host)
            value = self.fixture(host)
            self.records(value, host).pop()
            with self.assertRaisesRegex(ValueError, "missing"):
                discovery.validate_inventory(value, host)
        value = self.fixture("codex")
        self.records(value, "codex")[0].pop("enabled")
        with self.assertRaisesRegex(ValueError, "enabled"):
            discovery.validate_inventory(value, "codex")
        value = self.fixture("codex")
        value["result"]["data"][0]["errors"] = [{"path": "bad", "message": "invalid frontmatter"}]
        with self.assertRaisesRegex(ValueError, "errors"):
            discovery.validate_inventory(value, "codex")

    def test_raw_vendor_wrong_host_override_and_fake_paths_fail(self):
        for host in ("codex", "opencode"):
            key = "path" if host == "codex" else "location"
            for wrong in (discovery.ROOT / "skills/code-mentor/SKILL.md",
                          discovery.ROOT / "runtimes" / ("opencode" if host == "codex" else "codex") / "catalogue/code-mentor/SKILL.md",
                          discovery.ROOT / "runtimes" / host / "catalogue/grill-me/SKILL.md",
                          discovery.ROOT / "does-not-exist/SKILL.md"):
                value = self.fixture(host)
                record = next(r for r in self.records(value, host)
                              if r["name"].split(":")[-1] == ("grill-me" if "grill-me" in str(wrong) else "code-mentor"))
                record[key] = str(wrong)
                with self.assertRaisesRegex(ValueError, "path mismatch|missing skill"):
                    discovery.validate_inventory(value, host)
            value = self.fixture(host)
            self.records(value, host)[0][key] = "relative/SKILL.md"
            with self.assertRaisesRegex(ValueError, "invalid skill location"):
                discovery.validate_inventory(value, host)

    def test_opencode_real_symlink_ownership_is_accepted_and_lookalike_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            value = self.fixture("opencode")
            record = next(r for r in value if r["name"] == "glab-api")
            link = directory / "gitlab-cli-skills"
            link.symlink_to(discovery.ROOT / "runtimes/opencode/catalogue/gitlab-cli-skills", target_is_directory=True)
            record["location"] = str(link / "glab-api/SKILL.md")
            self.assertEqual(discovery.validate_inventory(value, "opencode")["nested"], 37)
            fake = directory / "unowned/runtimes/opencode/catalogue/gitlab-cli-skills/glab-api/SKILL.md"
            fake.parent.mkdir(parents=True)
            fake.write_bytes(Path(record["location"]).read_bytes())
            record["location"] = str(fake)
            with self.assertRaisesRegex(ValueError, "path mismatch"):
                discovery.validate_inventory(value, "opencode")

    def test_each_codex_cwd_is_complete_and_transcript_notifications_are_ignored(self):
        value = self.fixture("codex")
        second = copy.deepcopy(value["result"]["data"][0])
        second["cwd"] = "/another/project"
        value["result"]["data"].append(second)
        self.assertEqual(discovery.validate_inventory([{"id": 1, "result": {}}, value, {"method": "notice"}], "codex")["cwd_count"], 2)
        second["skills"].pop()
        with self.assertRaisesRegex(ValueError, "missing"):
            discovery.validate_inventory(value, "codex")

    def test_explicit_installed_root_requires_matching_receipt_and_artifacts(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            paths = list(discovery.expected_identities(host="codex").values())
            paths += [Path("runtimes/codex/catalogue/.atlas-catalogue.json"), Path("references/skill-registry.json"),
                      Path("references/skills-manifest.json"), Path(".codex-plugin/plugin.json")]
            for relative in paths:
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(discovery.ROOT / relative, target)
            value = self.fixture("codex")
            for record in self.records(value, "codex"):
                record["path"] = str(root / Path(record["path"]).relative_to(discovery.ROOT))
            self.assertEqual(discovery.validate_inventory(value, "codex", root)["entries"], 156)
            (root / "runtimes/codex/catalogue/.atlas-catalogue.json").write_text("forged receipt")
            with self.assertRaisesRegex(ValueError, "differs"):
                discovery.validate_inventory(value, "codex", root)

    def test_isolated_direct_cli_invocation_from_unrelated_cwd(self):
        with tempfile.TemporaryDirectory() as work:
            input_path = Path(work) / "inventory.json"
            input_path.write_text(json.dumps(self.fixture("codex")))
            result = subprocess.run([sys.executable, "-I", str(discovery.ROOT / "scripts/runtime_discovery.py"),
                                     "codex", "--input", str(input_path), "--installed-root", str(discovery.ROOT)],
                                    cwd=work, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["entries"], 156)


if __name__ == "__main__":
    unittest.main()
