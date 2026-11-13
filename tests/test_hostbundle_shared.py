"""Tests for the shared-source hosts of scripts/hostbundle.py (ticket B8, #47).

Claude Code, Codex and OpenCode consume their orchestrator skills and role
files IN PLACE (the repository root, ``runtimes/codex``, ``runtimes/opencode``),
so their profiles have ``layout: in-tree``: :func:`hostbundle.build` renders
every output from the one template under ``references/host-sources`` and
``--verify`` fails when a tracked output differs. Antigravity keeps its bundle
directory and is built from the rendered Claude sources, so ``--host all
--verify`` covers all four hosts.
"""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import shutil
import sys
import tempfile
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import hostbundle  # noqa: E402

IN_TREE = ("claude", "codex", "opencode")


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = hostbundle.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def profile(host: str, root: pathlib.Path = _ROOT) -> dict:
    return hostbundle.load_profile(hostbundle.default_profile_path(host, root))


class _TempRepo(unittest.TestCase):
    """A minimal source root: the shared sources, the in-tree profiles and outputs."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.td.name)
        shutil.copytree(_ROOT / "references" / "host-sources", self.root / "references" / "host-sources")
        (self.root / "references" / "host-profiles").mkdir(parents=True)
        for host in IN_TREE:
            shutil.copy(hostbundle.default_profile_path(host), self.root / "references" / "host-profiles")
            for rel in hostbundle.build(_ROOT, profile(host)):
                dest = self.root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(_ROOT / rel, dest)

    def tearDown(self):
        self.td.cleanup()


class TestCommittedSharedHosts(unittest.TestCase):
    def test_each_in_tree_host_matches_its_rendered_sources(self):
        for host in IN_TREE:
            with self.subTest(host=host):
                self.assertEqual(hostbundle.verify(_ROOT, profile(host), _ROOT), [])

    def test_the_outputs_are_exactly_the_files_each_host_consumes(self):
        expect = {
            "claude": {"skills/atlas/SKILL.md", "agents/elite-coder.md"},
            "codex": {"runtimes/codex/skill/atlas/SKILL.md", "runtimes/codex/roles/elite-coder.md"},
            "opencode": {"runtimes/opencode/skill/atlas/SKILL.md", "runtimes/opencode/agent/elite-coder.md"},
        }
        for host, some in expect.items():
            files = hostbundle.build(_ROOT, profile(host))
            self.assertLessEqual(some, set(files), host)
            self.assertEqual(len(files), 3 + 7, host)

    def test_verify_all_covers_four_hosts_on_the_real_tree(self):
        rc, out, err = run("--host", "all", "--verify")
        self.assertEqual(rc, 0, err)
        for host in IN_TREE + ("antigravity",):
            self.assertIn(host, out)


class TestDrift(_TempRepo):
    def test_an_edited_output_is_drift_for_that_host_only(self):
        target = self.root / "runtimes" / "codex" / "roles" / "planner.md"
        target.write_bytes(target.read_bytes() + b"hand edit\n")
        self.assertEqual(hostbundle.verify(self.root, profile("claude", self.root), self.root), [])
        drift = hostbundle.verify(self.root, profile("codex", self.root), self.root)
        self.assertEqual(drift, ["differs: runtimes/codex/roles/planner.md"])

    def test_an_edited_shared_line_is_drift_for_every_host(self):
        tpl = self.root / "references" / "host-sources" / "agents" / "planner.md.tmpl"
        text = tpl.read_text(encoding="utf-8")
        shared = next(line for line in text.splitlines() if line.startswith("You "))
        tpl.write_text(text.replace(shared, shared + " (edited)", 1), encoding="utf-8")
        for host in IN_TREE:
            with self.subTest(host=host):
                self.assertTrue(hostbundle.verify(self.root, profile(host, self.root), self.root))

    def test_a_missing_output_is_drift(self):
        (self.root / "runtimes" / "opencode" / "skill" / "atlas-weave" / "SKILL.md").unlink()
        drift = hostbundle.verify(self.root, profile("opencode", self.root), self.root)
        self.assertEqual(drift, ["missing: runtimes/opencode/skill/atlas-weave/SKILL.md"])

    def test_cli_verify_exits_1_and_names_host_and_path(self):
        target = self.root / "agents" / "planner.md"
        target.write_bytes(b"x\n")
        rc, _, err = run("--host", "claude", "--verify", "--source-root", str(self.root))
        self.assertEqual(rc, 1)
        self.assertIn("claude", err)
        self.assertIn("agents/planner.md", err)

    def test_verify_all_fails_when_any_host_drifts(self):
        rc, out, _ = run("--host", "all", "--verify", "--source-root", str(self.root))
        self.assertEqual(rc, 0)
        target = self.root / "runtimes" / "opencode" / "agent" / "planner.md"
        target.write_bytes(b"drift\n")
        rc, out, err = run("--host", "all", "--verify", "--source-root", str(self.root))
        self.assertEqual(rc, 1)
        self.assertIn("claude", out)
        self.assertIn("opencode", err)

    def test_all_is_verify_only(self):
        rc, _, err = run("--host", "all", "--source-root", str(self.root))
        self.assertEqual(rc, 2)
        self.assertIn("verify-only", err)

    def test_writing_regenerates_in_place_and_a_second_write_changes_nothing(self):
        target = self.root / "runtimes" / "opencode" / "agent" / "planner.md"
        original = target.read_bytes()
        target.write_bytes(b"stale\n")
        rc, _, err = run("--host", "opencode", "--source-root", str(self.root))
        self.assertEqual(rc, 0, err)
        self.assertEqual(target.read_bytes(), original)
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()}
        rc, out, _ = run("--host", "opencode", "--source-root", str(self.root))
        self.assertEqual(rc, 0)
        self.assertIn("0 changed", out)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()})


class TestSourcesAreValidated(_TempRepo):
    def sources(self) -> pathlib.Path:
        return self.root / "references" / "host-sources" / "sources.json"

    def expect_build_error(self, host: str = "codex") -> str:
        rc, _, err = run("--host", host, "--verify", "--source-root", str(self.root))
        self.assertEqual(rc, 2, err)
        return err

    def test_a_missing_template_is_a_build_error(self):
        (self.root / "references" / "host-sources" / "agents" / "planner.md.tmpl").unlink()
        self.assertIn("planner", self.expect_build_error())

    def test_an_unlisted_template_is_a_build_error(self):
        extra = self.root / "references" / "host-sources" / "agents" / "stray.md.tmpl"
        extra.write_text("x\n", encoding="utf-8")
        self.assertIn("stray", self.expect_build_error())

    def test_a_malformed_region_is_a_build_error_naming_the_template(self):
        tpl = self.root / "references" / "host-sources" / "skills" / "atlas.md.tmpl"
        tpl.write_text(tpl.read_text(encoding="utf-8") + "<!-- atlas-host: codex -->\n", encoding="utf-8")
        self.assertIn("atlas.md.tmpl", self.expect_build_error())

    def test_a_profile_host_not_declared_by_the_sources_is_a_build_error(self):
        data = json.loads(self.sources().read_text())
        data["hosts"] = [h for h in data["hosts"] if h != "codex"]
        self.sources().write_text(json.dumps(data))
        self.expect_build_error("codex")

    def test_an_output_pattern_escaping_the_root_is_refused(self):
        path = self.root / "references" / "host-profiles" / "codex.json"
        data = json.loads(path.read_text())
        data["outputs"]["agents"] = "../outside/{name}.md"
        path.write_text(json.dumps(data))
        self.assertIn("unsafe", self.expect_build_error())

    def test_an_in_tree_profile_missing_from_the_sources_fails_verify_all(self):
        path = self.root / "references" / "host-profiles" / "kimi.json"
        data = json.loads((self.root / "references" / "host-profiles" / "codex.json").read_text())
        data["host"] = "kimi"
        path.write_text(json.dumps(data))
        rc, _, err = run("--host", "all", "--verify", "--source-root", str(self.root))
        self.assertEqual(rc, 2)
        self.assertIn("kimi", err)

    def test_out_is_refused_for_an_in_tree_host(self):
        rc, _, err = run("--host", "codex", "--out", str(self.root / "elsewhere"),
                         "--source-root", str(self.root))
        self.assertEqual(rc, 2)
        self.assertIn("--out", err)
        self.assertFalse((self.root / "elsewhere").exists())

    def test_two_kinds_rendering_to_one_path_is_refused(self):
        path = self.root / "references" / "host-profiles" / "codex.json"
        data = json.loads(path.read_text())
        data["outputs"]["agents"] = "runtimes/codex/x.md"
        path.write_text(json.dumps(data))
        self.expect_build_error()


if __name__ == "__main__":
    unittest.main()
