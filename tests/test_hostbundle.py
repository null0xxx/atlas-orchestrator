"""Tests for ``scripts/hostbundle.py`` -- the host bundle generator (ticket A6, #34).

The seam under test is the generator CLI: ``main(argv)`` builds a complete
Antigravity plugin root from the canonical sources plus the host profile, and
``--verify`` regenerates into a temp dir and compares. Every assertion reads
the GENERATED tree (or ``agy``'s own verdict on it), never prompt wording.

``TestAgyStrictValidation`` runs the real ``agy plugin validate --strict
--json`` when ``agy`` is on PATH and otherwise skips LOUDLY with the reason
``NOT RUN: agy not installed`` -- a skip is never reported as a pass.
"""
from __future__ import annotations

import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import hostbundle  # noqa: E402

_PROFILE = _ROOT / "references" / "host-profiles" / "antigravity.json"
_SKILLS = {"atlas", "atlas-weave", "atlas-resume"}
_ROLES = {
    "code-quality-critic",
    "context-scout",
    "correctness-critic",
    "elite-coder",
    "integration-critic",
    "planner",
    "security-critic",
}
_LIMIT = 24000
_WRITE_OR_SHELL = {
    "run_command",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "invoke_subagent",
    "define_subagent",
}


def _run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = hostbundle.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _tree(root: pathlib.Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _frontmatter(text: str) -> tuple[list[str], str]:
    """Return (frontmatter lines, body) of a generated markdown file."""
    assert text.startswith("---\n"), text[:40]
    end = text.index("\n---\n", 4)
    return text[4:end].split("\n"), text[end + 5:]


def _tools_block(lines: list[str]) -> list[str] | None:
    """Return the YAML block-list under ``tools:`` or None when not a list."""
    for i, line in enumerate(lines):
        if line == "tools:":
            items = []
            for nxt in lines[i + 1:]:
                m = re.fullmatch(r"  - ([a-z_]+)", nxt)
                if not m:
                    break
                items.append(m.group(1))
            return items
        if line.startswith("tools:"):
            return None  # scalar or flow form -- not the block list we emit
    return None


class _GeneratedBundle(unittest.TestCase):
    """One generated bundle shared by the shape tests (generation is ~1s)."""

    tmp: tempfile.TemporaryDirectory
    bundle: pathlib.Path

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.bundle = pathlib.Path(cls.tmp.name) / "bundle"
        rc, _, err = _run(["--host", "antigravity", "--out", str(cls.bundle)])
        if rc != 0:
            raise AssertionError(f"generation failed rc={rc}: {err}")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class TestDeterminism(unittest.TestCase):
    def test_two_runs_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = pathlib.Path(td) / "a", pathlib.Path(td) / "b"
            self.assertEqual(_run(["--host", "antigravity", "--out", str(a)])[0], 0)
            self.assertEqual(_run(["--host", "antigravity", "--out", str(b)])[0], 0)
            ta, tb = _tree(a), _tree(b)
            self.assertGreater(len(ta), 20)
            self.assertEqual(sorted(ta), sorted(tb))
            for rel in ta:
                self.assertEqual(ta[rel], tb[rel], rel)

    def test_build_is_pure_over_the_source(self):
        profile = hostbundle.load_profile(_PROFILE)
        self.assertEqual(hostbundle.build(_ROOT, profile), hostbundle.build(_ROOT, profile))


class TestWriteDiscipline(unittest.TestCase):
    def test_refuses_to_overwrite_an_existing_destination(self):
        with tempfile.TemporaryDirectory() as td:
            dest = pathlib.Path(td) / "bundle"
            dest.mkdir()
            (dest / "keep.txt").write_text("mine\n", encoding="utf-8")
            rc, _, err = _run(["--host", "antigravity", "--out", str(dest)])
            self.assertNotEqual(rc, 0)
            self.assertIn("exists", err)
            self.assertEqual(_tree(dest), {"keep.txt": b"mine\n"})

    def test_invalid_build_writes_nothing(self):
        """A SKILL.md that cannot fit the load limit fails validation BEFORE any write."""
        with tempfile.TemporaryDirectory() as td:
            profile = json.loads(_PROFILE.read_text(encoding="utf-8"))
            profile["skill_load_limit_bytes"] = 500
            prof = pathlib.Path(td) / "tiny.json"
            prof.write_text(json.dumps(profile), encoding="utf-8")
            dest = pathlib.Path(td) / "bundle"
            rc, _, err = _run(["--host", "antigravity", "--profile", str(prof), "--out", str(dest)])
            self.assertNotEqual(rc, 0)
            self.assertIn("SKILL.md", err)
            self.assertFalse(dest.exists())
            self.assertEqual(sorted(p.name for p in pathlib.Path(td).iterdir()), ["tiny.json"])


class TestVerifyMode(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dest = pathlib.Path(self._td.name) / "bundle"
        self.assertEqual(_run(["--host", "antigravity", "--out", str(self.dest)])[0], 0)

    def tearDown(self):
        self._td.cleanup()

    def _verify(self):
        return _run(["--host", "antigravity", "--out", str(self.dest), "--verify"])

    def test_clean_bundle_verifies(self):
        rc, out, _ = self._verify()
        self.assertEqual(rc, 0, out)

    def test_hand_edit_fails_verify(self):
        target = self.dest / "agents" / "security-critic.md"
        target.write_text(target.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
        rc, _, err = self._verify()
        self.assertEqual(rc, 1)
        self.assertIn("agents/security-critic.md", err)

    def test_extra_file_fails_verify(self):
        (self.dest / "skills" / "rogue").mkdir()
        (self.dest / "skills" / "rogue" / "SKILL.md").write_text("x\n", encoding="utf-8")
        rc, _, err = self._verify()
        self.assertEqual(rc, 1)
        self.assertIn("skills/rogue/SKILL.md", err)

    def test_missing_file_fails_verify(self):
        (self.dest / "hooks.json").unlink()
        rc, _, err = self._verify()
        self.assertEqual(rc, 1)
        self.assertIn("hooks.json", err)

    def test_missing_bundle_fails_verify(self):
        shutil.rmtree(self.dest)
        rc, _, _ = self._verify()
        self.assertEqual(rc, 1)


class TestSkills(_GeneratedBundle):
    def test_exactly_three_skills(self):
        skill_dirs = {p.name for p in (self.bundle / "skills").iterdir() if p.is_dir()}
        self.assertEqual(skill_dirs, _SKILLS)
        self.assertEqual(
            {p.parent.name for p in self.bundle.rglob("SKILL.md")}, _SKILLS,
            "a SKILL.md outside the three first-party skills would be loaded as a skill",
        )

    def test_every_skill_md_within_host_load_limit(self):
        found = list(self.bundle.rglob("SKILL.md"))
        self.assertEqual(len(found), 3)
        for path in found:
            size = path.stat().st_size
            self.assertLessEqual(size, _LIMIT, f"{path.relative_to(self.bundle)} is {size} bytes")

    def test_split_skill_points_at_every_stage_file_and_each_exists(self):
        skill = self.bundle / "skills" / "atlas"
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        refs = sorted((skill / "references").glob("*.md"))
        self.assertGreater(len(refs), 5)
        cited = re.findall(r"`skills/atlas/(references/[0-9]{2}-[a-z0-9-]+\.md)`", text)
        self.assertEqual(sorted(cited), [f"references/{ref.name}" for ref in refs])
        for rel in cited:
            self.assertTrue((skill / rel).is_file(), rel)

    def test_split_preserves_every_canonical_byte_of_the_body(self):
        canonical = (_ROOT / "skills" / "atlas" / "SKILL.md").read_text(encoding="utf-8")
        _, body = _frontmatter(canonical)
        skill = self.bundle / "skills" / "atlas"
        parts = "".join(p.read_text(encoding="utf-8") for p in sorted((skill / "references").glob("*.md")))
        # The lead (before the first split heading) stays inline; the rest is in stage files.
        lead = body[: len(body) - len(parts)]
        self.assertEqual(lead + parts, body)
        self.assertIn(lead.strip()[:200], (skill / "SKILL.md").read_text(encoding="utf-8"))

    def test_frontmatter_names_match_directories(self):
        for name in _SKILLS:
            lines, _ = _frontmatter((self.bundle / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
            self.assertIn(f"name: {name}", lines)


class TestAgents(_GeneratedBundle):
    def _agents(self):
        return {p.stem: p.read_text(encoding="utf-8") for p in (self.bundle / "agents").glob("*.md")}

    def test_seven_roles(self):
        self.assertEqual(set(self._agents()), _ROLES)

    def test_tools_are_yaml_lists_of_host_tool_names(self):
        profile = json.loads(_PROFILE.read_text(encoding="utf-8"))
        host_tools = {t for ts in profile["agents"]["tool_map"].values() for t in ts}
        host_tools |= set(profile["agents"]["base_tools"])
        for role, text in self._agents().items():
            lines, _ = _frontmatter(text)
            tools = _tools_block(lines)
            self.assertIsNotNone(tools, f"{role}: tools is not a YAML block list")
            self.assertTrue(tools, role)
            self.assertEqual(tools, sorted(set(tools)), role)
            self.assertLessEqual(set(tools), host_tools, role)

    def test_read_only_roles_get_no_write_and_no_shell(self):
        for role, text in self._agents().items():
            tools = set(_tools_block(_frontmatter(text)[0]) or [])
            if role == "elite-coder":
                self.assertIn("write_to_file", tools)
                self.assertIn("run_command", tools)
                continue
            self.assertFalse(tools & _WRITE_OR_SHELL, f"{role}: {sorted(tools & _WRITE_OR_SHELL)}")
            self.assertIn("view_file", tools, role)

    def test_models_are_valid_host_tiers(self):
        for role, text in self._agents().items():
            models = [ln for ln in _frontmatter(text)[0] if ln.startswith("model:")]
            self.assertEqual(len(models), 1, role)
            self.assertIn(models[0].split(":", 1)[1].strip(), {"pro", "flash", "inherit"}, role)

    def test_body_is_the_canonical_body(self):
        for role, text in self._agents().items():
            canonical = (_ROOT / "agents" / f"{role}.md").read_text(encoding="utf-8")
            self.assertEqual(_frontmatter(text)[1], _frontmatter(canonical)[1], role)


class TestPluginRoot(_GeneratedBundle):
    def test_manifest_has_at_most_three_prompts(self):
        manifest = json.loads((self.bundle / ".antigravity-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "atlas-orchestrator")
        self.assertLessEqual(len(manifest.get("suggestedPrompts", [])), 3)
        self.assertFalse((self.bundle / "plugin.json").exists(), "a root plugin.json would be shadowed")

    def test_hooks_rules_and_hook_scripts(self):
        hooks = json.loads((self.bundle / "hooks.json").read_text(encoding="utf-8"))
        self.assertTrue(hooks)
        self.assertFalse((self.bundle / "hooks" / "hooks.json").exists())
        for cmd in re.findall(r"\./(hooks/[A-Za-z0-9_.-]+\.sh)", json.dumps(hooks)):
            self.assertTrue((self.bundle / cmd).is_file(), cmd)
        self.assertTrue((self.bundle / "rules" / "AGENTS.md").is_file())
        self.assertFalse((self.bundle / "AGENTS.md").exists())

    def test_python_runtime_import_closure_is_complete(self):
        scripts = self.bundle / "scripts"
        self.assertTrue((scripts / "__init__.py").is_file())
        for mod in ("ctxstore", "verdict", "floorsynth", "resume", "validate", "rubric"):
            self.assertTrue((scripts / f"{mod}.py").is_file(), mod)
        bundled = {p.stem for p in scripts.glob("*.py")}
        for path in scripts.glob("*.py"):
            for dep in hostbundle.script_imports(path.read_text(encoding="utf-8")):
                self.assertIn(dep, bundled, f"{path.name} imports scripts.{dep}")

    def test_runtime_imports_from_the_bundle_alone(self):
        """The skills' core modules import with ONLY the bundle on sys.path."""
        code = "from scripts import ctxstore, verdict, floorsynth, validate, resume, rubric; print('ok')"
        proc = subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(self.bundle)!r}); {code}"],
            capture_output=True, text=True, cwd=self.bundle, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_no_python_caches_in_bundle(self):
        self.assertEqual([p for p in self.bundle.rglob("*") if "__pycache__" in p.parts or p.suffix == ".pyc"], [])


class TestCommittedBundle(unittest.TestCase):
    """The TRACKED bundle equals a fresh regeneration from the tracked sources."""

    def test_tracked_bundle_verifies(self):
        rc, out, err = _run(["--host", "antigravity", "--verify"])
        self.assertEqual(rc, 0, out + err)

    def test_bundle_location_is_scanned_by_no_host(self):
        profile = json.loads(_PROFILE.read_text(encoding="utf-8"))
        first = pathlib.PurePosixPath(profile["bundle_dir"]).parts[0]
        self.assertNotIn(first, {"skills", "agents", "rules", "hooks", "commands", ".claude", ".agents",
                                 ".agent", ".codex", ".opencode", ".antigravity-plugin", ".claude-plugin"})
        # Claude's discovery of the repo root is unchanged: its manifest names no bundle path.
        claude_manifest = (_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
        self.assertNotIn(profile["bundle_dir"], claude_manifest)


class TestAgyStrictValidation(_GeneratedBundle):
    """agy's own strict validator on the generated bundle (acceptance criterion A1)."""

    def test_agy_strict_validation(self):
        agy = shutil.which("agy")
        if agy is None:
            sys.stderr.write("\nNOT RUN: agy not installed -- Antigravity strict validation was NOT run\n")
            self.skipTest("NOT RUN: agy not installed")
        proc = subprocess.run(
            [agy, "plugin", "validate", str(self.bundle), "--strict", "--json"],
            capture_output=True, text=True, timeout=120,
        )
        report = json.loads(proc.stdout)
        errors = [f for f in report["findings"] if f["severity"] == "error"]
        warnings = [f for f in report["findings"] if f["severity"] == "warning"]
        self.assertEqual(proc.returncode, 0, json.dumps(report["findings"], indent=1))
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(report["components"]["agents"], 7)
        self.assertEqual(report["components"]["skills"], 3)
        self.assertFalse([f for f in report["findings"] if "only the first" in f["message"]])


if __name__ == "__main__":
    unittest.main()
