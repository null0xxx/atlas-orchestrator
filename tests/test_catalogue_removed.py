"""B9 (#48) acceptance 1: shipped source and every generated bundle hold no old catalogue entry.

Atlas publishes exactly ``atlas``, ``atlas-weave`` and ``atlas-resume`` on every host.
The only other skill packages in the tree are the pinned Matt Pocock Skills under
``references/upstream-skills/`` -- internal references no host scans, loaded by stage
and role through ``scripts/activation_contract.py``.

The old catalogue's names are read from Git history (``PRE_B9``), never retyped, so
the check cannot drift from what was actually shipped. Like the migration tests this
needs full history (CI uses ``fetch-depth: 0``) and fails loudly without it.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import unittest

from scripts import import_upstream

ROOT = pathlib.Path(__file__).resolve().parents[1]
PRE_B9 = "0912ef7"
THREE = {"atlas", "atlas-weave", "atlas-resume"}
#: Every place a host discovers Atlas skills, in the source tree and in each bundle.
HOST_SKILL_ROOTS = ("skills", "runtimes/codex/skill", "runtimes/opencode/skill",
                    "runtimes/antigravity/skill", "dist/antigravity/skills")
UPSTREAM = "references/upstream-skills"
#: The pinned tree and the Antigravity bundle's copy of it at the same relative path
#: (B10d, #54) -- internal references outside every host skill root.
UPSTREAM_TREES = (UPSTREAM, "dist/antigravity/" + UPSTREAM)
#: Files and trees that only served the removed catalogue.
RETIRED = ("references/skill-registry.json", "references/skill-registry.md",
           "references/skills-manifest.json", "references/skill-overrides.json",
           "scripts/skillregistry.py", "scripts/skillselect.py", "scripts/skillextract.py",
           "scripts/catalogue.py", "runtimes/codex/catalogue", "runtimes/opencode/catalogue",
           "docs/catalogue-support.md")


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=str(ROOT), check=True,
                         capture_output=True).stdout.decode()
    return [rel for rel in out.split("\0") if rel]


def _old_catalogue_names() -> set[str]:
    try:
        out = subprocess.run(["git", "ls-tree", "-d", "--name-only", PRE_B9, "skills/"],
                             cwd=str(ROOT), check=True, capture_output=True, text=True).stdout
    except subprocess.CalledProcessError as exc:
        raise AssertionError("cannot read %s from Git history (shallow clone?): %s"
                             % (PRE_B9, exc.stderr)) from exc
    return {line.split("/", 1)[1] for line in out.split()} - THREE


class TestNoOldCatalogueEntry(unittest.TestCase):
    def test_the_old_population_is_the_real_one(self):
        names = _old_catalogue_names()
        self.assertEqual(len(names), 116)  # 114 vendored packages + grill-me + grilling
        self.assertTrue({"grill-me", "grilling", "xlsx", "gitlab-cli-skills"} <= names)

    def test_every_host_skill_root_holds_exactly_the_three(self):
        for root in HOST_SKILL_ROOTS:
            with self.subTest(root=root):
                dirs = {p.name for p in (ROOT / root).iterdir() if p.is_dir()}
                self.assertEqual(dirs, THREE)

    def test_tracked_skill_packages_are_the_three_per_host_and_the_pinned_upstream_set(self):
        packages = {rel.rsplit("/", 1)[0] for rel in _tracked() if rel.rsplit("/", 1)[-1] == "SKILL.md"}
        expected = {"%s/%s" % (root, name) for root in HOST_SKILL_ROOTS for name in THREE}
        expected |= {"%s/%s" % (tree, name) for tree in UPSTREAM_TREES
                     for name in import_upstream.PINNED_SKILLS}
        self.assertEqual(sorted(packages - expected), [], "unexpected skill package(s)")
        self.assertEqual(sorted(expected - packages), [], "missing skill package(s)")

    def test_no_old_catalogue_name_survives_as_a_shipped_directory(self):
        old = _old_catalogue_names()
        offenders = sorted(rel for rel in _tracked()
                           if not rel.startswith(tuple(tree + "/" for tree in UPSTREAM_TREES))
                           and any(part in old for part in rel.split("/")[:-1]))
        self.assertEqual(offenders, [])

    def test_the_retired_data_scripts_and_trees_are_gone(self):
        tracked = _tracked()
        for retired in RETIRED:
            with self.subTest(retired=retired):
                self.assertFalse((ROOT / retired).exists(), retired)
                self.assertFalse(any(rel == retired or rel.startswith(retired + "/") for rel in tracked))

    def test_no_bundle_carries_catalogue_data(self):
        bundle = [rel for rel in _tracked() if rel.startswith("dist/")]
        self.assertTrue(bundle, "no bundle file tracked: the scan is vacuous")
        for rel in bundle:
            name = rel.rsplit("/", 1)[-1]
            self.assertNotIn(name, {"skill-registry.json", "skill-overrides.json",
                                    "skills-manifest.json", "skillselect.py", "skillregistry.py",
                                    "skillextract.py", "catalogue.py", ".atlas-catalogue.json"}, rel)
        profile = json.loads((ROOT / "references/host-profiles/antigravity.json").read_text())
        self.assertEqual(sorted(profile["skills"]), sorted(THREE))
        for carried in profile["copy"]:
            self.assertNotIn(carried, RETIRED)

    def test_the_pinned_upstream_tree_and_its_provenance_stay(self):
        for rel in ("LICENSE", "provenance.json"):
            self.assertTrue((ROOT / UPSTREAM / rel).is_file(), rel)
        provenance = json.loads((ROOT / UPSTREAM / "provenance.json").read_text())
        self.assertEqual((provenance["tag"], provenance["commit"]),
                         ("v1.3.2", "d1478fcb140db0b93c0c8df17bcfd311844749d0"))


if __name__ == "__main__":
    unittest.main()
