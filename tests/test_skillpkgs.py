"""Unit tests for scripts/skillpkgs.py (the shared skill-package-aware walk).

The walk is consumed by BOTH doc gates (scripts/check_artifact_naming.py and
scripts/inventory_drift.py), so this module also pins that the two gates
exempt the SAME fixture package — the exemption must never drift between
consumers again.
"""
import contextlib
import io
import pathlib
import tempfile
import unittest

from scripts import check_artifact_naming, inventory_drift, skillpkgs


class _TempTreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, rel_path):
        path = self.root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    def _make_package(self):
        # One vendored package: manifest file + payload markdown at two
        # depths — ALL of it third-party data the walk must not descend into.
        self._touch("skills/demo/SKILL.md")
        self._touch("skills/demo/CAPABILITY.md")
        self._touch("skills/demo/references/style_contract.md")


class TestWalkMarkdown(_TempTreeCase):
    def test_yields_markdown_only(self):
        self._touch("docs/a.md")
        self._touch("docs/b.txt")  # not markdown
        self._touch("top.md")
        found = list(skillpkgs.walk_markdown(self.root, frozenset()))
        self.assertEqual(sorted(found), ["docs/a.md", "top.md"])

    def test_package_dir_not_walked(self):
        self._make_package()
        self._touch("docs/a.md")
        found = list(skillpkgs.walk_markdown(self.root, frozenset()))
        self.assertEqual(found, ["docs/a.md"])

    def test_skip_segments_pruned(self):
        self._touch("node_modules/pkg/README.md")
        self._touch(".git/hooks/x.md")
        self._touch("docs/a.md")
        found = list(skillpkgs.walk_markdown(self.root, {".git", "node_modules"}))
        self.assertEqual(found, ["docs/a.md"])

    def test_is_package_dir_predicate(self):
        self.assertTrue(skillpkgs.is_package_dir(["SKILL.md", "x.md"]))
        self.assertFalse(skillpkgs.is_package_dir(["x.md"]))


class TestExemptionIsScopedToDeclaredPackageRoots(_TempTreeCase):
    """B9 (#48): only a package at a DECLARED location is exempt.

    With the vendored catalogue gone, the packages left are the three first-party
    skills (and their generated host copies) and the pinned upstream references. A
    ``SKILL.md`` anywhere else no longer buys its directory's markdown an exemption:
    narrowing the walk can only make the doc gates see MORE first-party docs.
    """

    def test_every_declared_root_is_exempt(self):
        for rel in ("skills/demo", "runtimes/codex/skill/demo", "runtimes/opencode/skill/demo",
                    "runtimes/antigravity/skill/demo", "dist/antigravity/skills/demo",
                    "references/upstream-skills/demo",
                    "dist/antigravity/references/upstream-skills/demo"):
            with self.subTest(rel=rel):
                self.assertTrue(skillpkgs.is_package_root(rel))
                self._touch(rel + "/SKILL.md")
                self._touch(rel + "/PAYLOAD-Upper.md")
        self.assertEqual(list(skillpkgs.walk_markdown(self.root, frozenset())), [])

    def test_a_skill_md_elsewhere_exempts_nothing(self):
        for rel in ("docs/guide", "runtimes/codex/catalogue/demo", "references/demo",
                    "skills/demo/nested", "references/upstream-skills",
                    "dist/antigravity/references/upstream-skills", "dist/antigravity/references/demo"):
            with self.subTest(rel=rel):
                self.assertFalse(skillpkgs.is_package_root(rel))
        self._touch("docs/guide/SKILL.md")
        self._touch("docs/guide/Hidden-Doc.md")
        self._touch("runtimes/codex/catalogue/demo/SKILL.md")
        self._touch("runtimes/codex/catalogue/demo/references/guide.md")
        found = sorted(skillpkgs.walk_markdown(self.root, frozenset()))
        self.assertEqual(found, ["docs/guide/Hidden-Doc.md", "docs/guide/SKILL.md",
                                 "runtimes/codex/catalogue/demo/SKILL.md",
                                 "runtimes/codex/catalogue/demo/references/guide.md"])

    def test_the_real_tree_has_only_declared_packages(self):
        repo = pathlib.Path(__file__).resolve().parents[1]
        packages = sorted(path.parent.relative_to(repo).as_posix()
                          for path in repo.rglob("SKILL.md")
                          if not any(part.startswith(".") for part in path.relative_to(repo).parts))
        self.assertTrue(packages, "no package found: the scan is vacuous")
        self.assertIn("references/upstream-skills/tdd", packages)
        self.assertIn("dist/antigravity/references/upstream-skills/tdd", packages)
        self.assertEqual([p for p in packages if not skillpkgs.is_package_root(p)], [])


class TestBothGatesExemptSamePackage(_TempTreeCase):
    """The pin: over ONE fixture tree both doc gates behave identically."""

    def _run_both(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            naming_rc = check_artifact_naming.main(["--root", str(self.root)])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            drift_rc = inventory_drift.main(["--root", str(self.root)])
        return naming_rc, drift_rc, out.getvalue() + err.getvalue()

    def test_both_gates_pass_over_the_fixture_package(self):
        self._make_package()
        naming_rc, drift_rc, output = self._run_both()
        self.assertEqual(naming_rc, 0, output)
        self.assertEqual(drift_rc, 0, output)

    def test_both_gates_flag_a_violation_outside_the_package(self):
        # The exemption is scoped to packages: a bad orphan .md at top level
        # fails the naming gate AND drifts the inventory gate.
        self._make_package()
        self._touch("Orphan-Bad.md")
        naming_rc, drift_rc, output = self._run_both()
        self.assertEqual(naming_rc, 1, output)
        self.assertEqual(drift_rc, 1, output)
        self.assertIn("Orphan-Bad.md", output)


if __name__ == "__main__":
    unittest.main()
