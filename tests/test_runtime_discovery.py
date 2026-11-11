"""Strict native inventory contracts, with real local artifact paths and no models.

B9 (#48): Atlas publishes exactly ``atlas``, ``atlas-weave`` and ``atlas-resume`` on
every host. The validator must report exactly those three per host and REJECT any
extra Atlas-owned name -- an old catalogue entry, a retired native override such as
``grill-me``, or a bundled upstream reference that a host somehow discovered.
"Atlas-owned" means: carried by the Atlas Codex plugin, or located inside the
trusted installed Atlas root. A same-named skill the user installed elsewhere is
not Atlas's and is ignored, never rejected.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import runtime_discovery as discovery

THREE = {"atlas", "atlas-weave", "atlas-resume"}


class _Fixture(unittest.TestCase):
    def fixture(self, host, root=discovery.ROOT):
        identities = discovery.expected_identities(host=host)
        if host == "codex":
            skills = [{"name": "atlas-orchestrator:" + name,
                       "pluginId": "atlas-orchestrator@atlas-orchestrator",
                       "path": str(root / path), "enabled": True,
                       "scope": "user", "description": "native fixture"}
                      for name, path in identities.items()]
            return {"id": 2, "result": {"data": [{"cwd": str(root), "errors": [], "skills": skills}]}}
        return [{"name": name, "location": str(root / path)} for name, path in identities.items()]

    def records(self, value, host):
        return value["result"]["data"][0]["skills"] if host == "codex" else value


class TestExactlyThreeAtlasSkills(_Fixture):
    def test_native_set_is_exactly_the_three_first_party_skills(self):
        self.assertEqual(set(discovery.NATIVE), THREE)

    def test_expected_host_inventory_is_exactly_three(self):
        for host in ("codex", "opencode"):
            with self.subTest(host=host):
                identities = discovery.expected_identities(host=host)
                self.assertEqual(set(identities), THREE)
                for name in THREE:
                    self.assertEqual(identities[name],
                                     Path("runtimes") / host / "skill" / name / "SKILL.md")
                value = self.fixture(host)
                if host == "codex":
                    self.records(value, host).append({"name": "unrelated", "pluginId": None})
                else:
                    value.append({"name": "unrelated", "location": "<built-in>"})
                report = discovery.validate_inventory(value, host)
                self.assertEqual(report["entries"], 3)
                self.assertEqual(report["native"], sorted(THREE))
                self.assertNotIn("nested", report)

    def test_unknown_host_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown host"):
            discovery.expected_identities(host="claude")


class TestExtraAtlasOwnedNameIsRejected(_Fixture):
    """Acceptance criterion 2 of #48: any extra Atlas-owned skill name fails."""

    def test_codex_plugin_skill_outside_the_three_is_rejected(self):
        for extra in ("grill-me", "grilling", "code-mentor", "tdd"):
            with self.subTest(extra=extra):
                value = self.fixture("codex")
                record = dict(self.records(value, "codex")[0], name="atlas-orchestrator:" + extra)
                self.records(value, "codex").append(record)
                with self.assertRaisesRegex(ValueError, "unexpected Atlas identity: " + extra):
                    discovery.validate_inventory(value, "codex")

    def test_opencode_skill_located_inside_the_atlas_root_is_rejected(self):
        # A bundled upstream reference, a retired override's name and an old
        # catalogue name, each discovered at a location inside the trusted root.
        for extra, rel in (("tdd", "references/upstream-skills/tdd/SKILL.md"),
                           ("grilling", "references/upstream-skills/grilling/SKILL.md"),
                           ("code-mentor", "skills/atlas/SKILL.md")):
            with self.subTest(extra=extra):
                value = self.fixture("opencode")
                value.append({"name": extra, "location": str(discovery.ROOT / rel)})
                with self.assertRaisesRegex(ValueError, "unexpected Atlas identity: " + extra):
                    discovery.validate_inventory(value, "opencode")

    def test_codex_user_skill_located_inside_the_atlas_root_is_rejected(self):
        value = self.fixture("codex")
        self.records(value, "codex").append(
            {"name": "tdd", "pluginId": None, "enabled": True,
             "path": str(discovery.ROOT / "references/upstream-skills/tdd/SKILL.md")})
        with self.assertRaisesRegex(ValueError, "unexpected Atlas identity: tdd"):
            discovery.validate_inventory(value, "codex")

    def test_same_named_skill_outside_the_atlas_root_is_the_users_and_ignored(self):
        with tempfile.TemporaryDirectory() as work:
            upstream = Path(work) / "upstream-plugin" / "grilling" / "SKILL.md"
            upstream.parent.mkdir(parents=True)
            upstream.write_text("upstream grilling\n")
            value = self.fixture("opencode")
            value.append({"name": "grilling", "location": str(upstream)})
            self.assertEqual(discovery.validate_inventory(value, "opencode")["entries"], 3)
            codex = self.fixture("codex")
            self.records(codex, "codex").append(
                {"name": "grilling", "pluginId": "mattpocock-skills@mattpocock-skills",
                 "enabled": True, "path": str(upstream)})
            self.assertEqual(discovery.validate_inventory(codex, "codex")["entries"], 3)

    def test_shipped_skill_tree_with_an_extra_package_is_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for host in ("codex", "opencode"):
                for name in THREE:
                    target = root / "runtimes" / host / "skill" / name / "SKILL.md"
                    target.parent.mkdir(parents=True)
                    target.write_text(name)
            (root / ".codex-plugin").mkdir()
            (root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps({"skills": ["./runtimes/codex/skill/"]}))
            for host in ("codex", "opencode"):
                self.assertEqual(set(discovery.expected_identities(root, host)), THREE)
            extra = root / "runtimes" / "opencode" / "skill" / "grill-me" / "SKILL.md"
            extra.parent.mkdir()
            extra.write_text("retired override")
            with self.assertRaisesRegex(ValueError, "extra=\\['grill-me'\\]"):
                discovery.expected_identities(root, "opencode")
            (root / "runtimes" / "codex" / "skill" / "atlas" / "SKILL.md").unlink()
            with self.assertRaisesRegex(ValueError, "missing=\\['atlas'\\]"):
                discovery.expected_identities(root, "codex")

    def test_codex_manifest_naming_any_other_skill_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name in THREE:
                target = root / "runtimes" / "codex" / "skill" / name / "SKILL.md"
                target.parent.mkdir(parents=True)
                target.write_text(name)
            (root / ".codex-plugin").mkdir()
            manifest = root / ".codex-plugin" / "plugin.json"
            for skills in (["./runtimes/codex/skill/", "./runtimes/codex/catalogue/xlsx/"],
                           ["./skills/"], []):
                with self.subTest(skills=skills):
                    manifest.write_text(json.dumps({"skills": skills}))
                    with self.assertRaisesRegex(ValueError, "Codex manifest"):
                        discovery.expected_identities(root, "codex")

    def test_the_committed_tree_carries_no_other_shipped_skill(self):
        for host in ("codex", "opencode", "antigravity"):
            with self.subTest(host=host):
                shipped = {p.name for p in (discovery.ROOT / "runtimes" / host / "skill").iterdir()
                           if p.is_dir()}
                self.assertEqual(shipped, THREE)
        manifest = json.loads((discovery.ROOT / ".codex-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["skills"], ["./runtimes/codex/skill/"])


class TestDuplicatedAtlasRoute(_Fixture):
    """B10 fix, defect 3: each Atlas skill must reach Codex exactly once.

    v4.10.0's atlasctl linked ``~/.codex/skills/<name>`` into the managed checkout AND
    installed the Codex plugin. Codex 0.167 then listed ``atlas-orchestrator:atlas``
    twice -- once with the Atlas ``pluginId``, once with ``pluginId: null`` from the
    link -- and this validator passed, because it judged only records inside the
    plugin cache. This is that inventory's shape.
    """

    def managed_checkout(self, home: Path) -> Path:
        checkout = home / ".local" / "share" / "atlas-orchestrator" / "current"
        for name in THREE:
            source = discovery.ROOT / "runtimes" / "codex" / "skill" / name
            shutil.copytree(source, checkout / "runtimes" / "codex" / "skill" / name)
        return checkout

    def duplicated(self, home: Path, checkout: Path):
        value = self.fixture("codex")
        for name in THREE:
            link = home / ".codex" / "skills" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(checkout / "runtimes" / "codex" / "skill" / name, target_is_directory=True)
            self.records(value, "codex").append(
                {"name": "atlas-orchestrator:" + name, "pluginId": None, "scope": "user",
                 "enabled": True, "path": str(link / "SKILL.md")})
        return value

    def test_a_link_into_the_managed_checkout_beside_the_plugin_is_a_duplicate(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            checkout = self.managed_checkout(home)
            value = self.duplicated(home, checkout)
            with self.assertRaisesRegex(ValueError, "duplicate Atlas identity: atlas, atlas-resume, "
                                        "atlas-weave \\(6 definitions"):
                discovery.validate_inventory(value, "codex", atlas_roots=(checkout,))

    def test_the_managed_checkout_of_the_home_is_an_atlas_root_by_default(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            checkout = self.managed_checkout(home)
            value = self.duplicated(home, checkout)
            with mock.patch.object(discovery.Path, "home", return_value=home):
                self.assertIn(checkout.resolve(), discovery.default_atlas_roots())
                with self.assertRaisesRegex(ValueError, "duplicate Atlas identity"):
                    discovery.validate_inventory(value, "codex")
            # Without that root the link is invisible -- the pre-fix false pass.
            self.assertEqual(discovery.validate_inventory(value, "codex", atlas_roots=())["entries"], 3)

    def test_the_cli_accepts_extra_atlas_roots(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work) / "home"
            checkout = self.managed_checkout(home)
            saved = Path(work) / "inventory.json"
            saved.write_text(json.dumps(self.duplicated(home, checkout)))
            argv = ["codex", "--input", str(saved), "--installed-root", str(discovery.ROOT)]
            with mock.patch.object(discovery.Path, "home", return_value=Path(work) / "elsewhere"):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(discovery.main(argv), 0)
                with self.assertRaisesRegex(ValueError, "duplicate Atlas identity"):
                    discovery.main(argv + ["--atlas-root", str(checkout)])

    def test_an_atlas_link_without_the_plugin_is_refused_on_codex(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            checkout = self.managed_checkout(home)
            value = self.duplicated(home, checkout)
            skills = self.records(value, "codex")
            skills[:] = [r for r in skills if r["pluginId"] is None]
            with self.assertRaisesRegex(ValueError, "not carried by the Atlas Codex plugin"):
                discovery.validate_inventory(value, "codex", atlas_roots=(checkout,))

    def test_a_same_named_user_skill_elsewhere_is_still_not_atlas(self):
        with tempfile.TemporaryDirectory() as work:
            mine = Path(work) / "mine" / "atlas" / "SKILL.md"
            mine.parent.mkdir(parents=True)
            mine.write_text("my own atlas\n")
            value = self.fixture("codex")
            self.records(value, "codex").append(
                {"name": "atlas", "pluginId": None, "scope": "user", "enabled": True,
                 "path": str(mine)})
            report = discovery.validate_inventory(value, "codex", atlas_roots=(Path(work) / "managed",))
            self.assertEqual(report["entries"], 3)

    def test_a_same_named_opencode_skill_outside_every_atlas_root_is_ignored(self):
        # Review of ec7f968 (MAJOR): OpenCode treated ANY record named like an Atlas
        # skill as Atlas's, so the user's own ~/mine/atlas raised a duplicate.
        with tempfile.TemporaryDirectory() as work:
            mine = Path(work) / "mine" / "atlas" / "SKILL.md"
            mine.parent.mkdir(parents=True)
            mine.write_text("my own atlas\n")
            value = self.fixture("opencode")
            value.append({"name": "atlas", "location": str(mine)})
            report = discovery.validate_inventory(value, "opencode", atlas_roots=())
            self.assertEqual(report["entries"], 3)

    def test_an_atlas_named_opencode_record_with_no_judgeable_location_fails_closed(self):
        for location in ("relative/SKILL.md", None, 7):
            with self.subTest(location=location):
                value = self.fixture("opencode")
                value.append({"name": "atlas", "location": location})
                with self.assertRaisesRegex(ValueError, "invalid skill location"):
                    discovery.validate_inventory(value, "opencode", atlas_roots=())

    def test_the_cli_and_the_function_share_one_default_root_set(self):
        # Extra --atlas-root values are added to the SAME defaults the function uses.
        with mock.patch.object(discovery, "validate_inventory", return_value={}) as validate, \
                tempfile.TemporaryDirectory() as work:
            saved = Path(work) / "inventory.json"
            saved.write_text("{}")
            with contextlib.redirect_stdout(io.StringIO()):
                discovery.main(["codex", "--input", str(saved), "--atlas-root", work])
            kwargs = validate.call_args.kwargs
            self.assertNotIn("atlas_roots", kwargs)
            self.assertEqual(kwargs["extra_atlas_roots"], (Path(work).resolve(),))

    def test_opencode_twice_from_atlas_roots_is_a_duplicate(self):
        with tempfile.TemporaryDirectory() as work:
            link = Path(work) / "atlas"
            link.symlink_to(discovery.ROOT / "runtimes/opencode/skill/atlas", target_is_directory=True)
            value = self.fixture("opencode")
            value.append({"name": "atlas", "location": str(link / "SKILL.md")})
            with self.assertRaisesRegex(ValueError, "duplicate Atlas identity: atlas \\(2"):
                discovery.validate_inventory(value, "opencode")

class TestInventoryShape(_Fixture):
    def test_missing_name_fails(self):
        names = discovery.expected_names()
        names.remove("atlas-weave")
        with self.assertRaisesRegex(ValueError, "missing"):
            discovery.validate_names(names)

    def test_disabled_duplicate_parser_errors_and_missing_records_fail(self):
        for host in ("codex", "opencode"):
            value = self.fixture(host)
            self.records(value, host)[0]["enabled"] = False
            with self.assertRaisesRegex(ValueError, "disabled"):
                discovery.validate_inventory(value, host)
            value = self.fixture(host)
            self.records(value, host).append(dict(self.records(value, host)[0]))
            with self.assertRaisesRegex(ValueError, "duplicate Atlas identity"):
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

    def test_raw_source_wrong_host_and_fake_paths_fail(self):
        for host in ("codex", "opencode"):
            key = "path" if host == "codex" else "location"
            other = "opencode" if host == "codex" else "codex"
            for wrong in (discovery.ROOT / "skills/atlas/SKILL.md",
                          discovery.ROOT / "runtimes" / other / "skill/atlas/SKILL.md",
                          discovery.ROOT / "does-not-exist/SKILL.md"):
                with self.subTest(host=host, wrong=str(wrong)):
                    value = self.fixture(host)
                    record = next(r for r in self.records(value, host)
                                  if r["name"].split(":")[-1] == "atlas")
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
            record = next(r for r in value if r["name"] == "atlas-weave")
            link = directory / "atlas-weave"
            link.symlink_to(discovery.ROOT / "runtimes/opencode/skill/atlas-weave", target_is_directory=True)
            record["location"] = str(link / "SKILL.md")
            self.assertEqual(discovery.validate_inventory(value, "opencode")["entries"], 3)
            fake = directory / "unowned/runtimes/opencode/skill/atlas-weave/SKILL.md"
            fake.parent.mkdir(parents=True)
            fake.write_bytes(Path(record["location"]).read_bytes())
            record["location"] = str(fake)
            # The lookalike lies outside every Atlas root, so it is not Atlas's and is
            # ignored (review of ec7f968); the inventory still fails: Atlas's own
            # atlas-weave is missing from it.
            with self.assertRaisesRegex(ValueError, "missing=\\['atlas-weave'\\]"):
                discovery.validate_inventory(value, "opencode")

    def test_each_codex_cwd_is_complete_and_transcript_notifications_are_ignored(self):
        value = self.fixture("codex")
        second = copy.deepcopy(value["result"]["data"][0])
        second["cwd"] = "/another/project"
        value["result"]["data"].append(second)
        self.assertEqual(discovery.validate_inventory(
            [{"id": 1, "result": {}}, value, {"method": "notice"}], "codex")["cwd_count"], 2)
        second["skills"].pop()
        with self.assertRaisesRegex(ValueError, "missing"):
            discovery.validate_inventory(value, "codex")

    def test_explicit_installed_root_requires_matching_artifacts(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            paths = list(discovery.expected_identities(host="codex").values())
            paths.append(Path(".codex-plugin/plugin.json"))
            for relative in paths:
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(discovery.ROOT / relative, target)
            value = self.fixture("codex", root)
            self.assertEqual(discovery.validate_inventory(value, "codex", root)["entries"], 3)
            (root / "runtimes/codex/skill/atlas/SKILL.md").write_text("forged skill")
            with self.assertRaisesRegex(ValueError, "differs"):
                discovery.validate_inventory(value, "codex", root)

    def test_isolated_direct_cli_invocation_from_unrelated_cwd(self):
        with tempfile.TemporaryDirectory() as work:
            input_path = Path(work) / "inventory.json"
            input_path.write_text(json.dumps(self.fixture("codex")))
            result = subprocess.run([sys.executable, "-I", str(discovery.ROOT / "scripts/runtime_discovery.py"),
                                     "codex", "--input", str(input_path), "--installed-root", str(discovery.ROOT)],
                                    cwd=work, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["entries"], 3)


if __name__ == "__main__":
    unittest.main()
