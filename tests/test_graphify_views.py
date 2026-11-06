"""Tests for scripts/graphify_views.py — dual-view Graphify architecture and invariant verification."""

import json
from pathlib import Path
import unittest

from scripts import graphify_views

_REPO_ROOT = Path(__file__).resolve().parents[1]


class TestGraphifyViewsConfiguration(unittest.TestCase):
    """Verify configuration and CLI argument construction."""

    def test_core_excludes_defined(self):
        """Agreed 5 vendor patterns are strictly defined in CORE_EXCLUDES."""
        expected = (
            "runtimes/codex/catalogue/",
            "runtimes/opencode/catalogue/",
            "skills/*/src/",
            "skills/*/assets/",
            "skills/*/tests/",
        )
        self.assertEqual(graphify_views.CORE_EXCLUDES, expected)

    def test_build_cmd_core(self):
        """Core command includes all 5 --exclude arguments and sets correct output dir."""
        cmd, env = graphify_views.build_graphify_cmd("core", repo_root=_REPO_ROOT)
        self.assertEqual(env.get("GRAPHIFY_OUT"), "graphify-out/core")
        self.assertEqual(env.get("GRAPHIFY_BACKEND"), "none")
        self.assertIn("extract", cmd)
        self.assertIn("--no-viz", cmd)
        self.assertIn("--force", cmd)
        self.assertIn("--allow-dedup-shrink", cmd)
        for pat in graphify_views.CORE_EXCLUDES:
            self.assertIn("--exclude", cmd)
            self.assertIn(pat, cmd)

    def test_build_cmd_full(self):
        """Full command has NO --exclude arguments and sets graphify-out/full."""
        cmd, env = graphify_views.build_graphify_cmd("full", repo_root=_REPO_ROOT)
        self.assertEqual(env.get("GRAPHIFY_OUT"), "graphify-out/full")
        self.assertEqual(env.get("GRAPHIFY_BACKEND"), "none")
        self.assertIn("extract", cmd)
        self.assertNotIn("--exclude", cmd)

    def test_invalid_view_rejected(self):
        """Invalid view name raises ValueError."""
        with self.assertRaises(ValueError):
            graphify_views.build_graphify_cmd("invalid_view")
        with self.assertRaises(ValueError):
            graphify_views.verify_invariants("invalid_view")

    def test_main_argv_handling(self):
        """main accepts optional argv and prints help on --help."""
        with self.assertRaises(SystemExit) as cm:
            graphify_views.main(["--help"])
        self.assertEqual(cm.exception.code, 0)


class TestGraphifyInvariantsWhenPresent(unittest.TestCase):
    """Verify structural invariants on generated artifacts if present on disk.

    If graphify-out artifacts are not present (e.g. clean CI checkout),
    tests gracefully skip without failing the standard build.
    """

    def setUp(self):
        self.core_graph_file = _REPO_ROOT / "graphify-out" / "core" / "graph.json"
        self.full_graph_file = _REPO_ROOT / "graphify-out" / "full" / "graph.json"

    def test_core_invariants_when_present(self):
        if not self.core_graph_file.exists():
            self.skipTest(f"{self.core_graph_file} does not exist — run 'make graphify-core' to generate")

        data = json.loads(self.core_graph_file.read_text(encoding="utf-8"))
        nodes = data.get("nodes", [])
        links = data.get("links", [])

        # Invariant 1: Zero dangling edges
        node_ids = {n["id"] for n in nodes}
        for link in links:
            self.assertIn(link["source"], node_ids, f"Dangling source: {link['source']}")
            self.assertIn(link["target"], node_ids, f"Dangling target: {link['target']}")

        # Invariant 2: Zero Rust AST nodes
        rust_nodes = [n for n in nodes if n.get("source_file", "").endswith(".rs")]
        self.assertEqual(len(rust_nodes), 0, f"Found {len(rust_nodes)} Rust nodes in Core view")

        # Invariant 3: Zero nodes from excluded vendor catalogues
        excluded_prefixes = (
            "runtimes/codex/catalogue/",
            "runtimes/opencode/catalogue/",
            "skills/fast-browser-use/src/",
            "skills/fast-browser-use/tests/",
        )
        for node in nodes:
            sf = node.get("source_file", "")
            for ep in excluded_prefixes:
                self.assertFalse(sf.startswith(ep), f"Vendor node found in Core: {sf}")

        # Invariant 4: Core orchestrator modules retained
        core_files = {
            "scripts/run_ledger.py",
            "scripts/fsm.py",
            "scripts/verdict.py",
            "scripts/verification_harness.py",
        }
        found_files = {n.get("source_file") for n in nodes if n.get("source_file")}
        for cf in core_files:
            self.assertIn(cf, found_files, f"Core module missing from graph: {cf}")

        # Invariant 5: Skill package manifests and filesystem entrypoints retained
        self.assertIn("skills/fast-browser-use/package.json", found_files)
        self.assertTrue((_REPO_ROOT / "skills/fast-browser-use/SKILL.md").exists())

        # Invariant 6: Architecture registry manifests tracked in manifest.json
        manifest_file = _REPO_ROOT / "graphify-out" / "core" / "manifest.json"
        if manifest_file.exists():
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            self.assertIn("references/skill-registry.json", manifest)
            self.assertIn("references/skills-manifest.json", manifest)

    def test_full_invariants_when_present(self):
        if not self.full_graph_file.exists():
            self.skipTest(f"{self.full_graph_file} does not exist — run 'make graphify-full' to generate")

        data = json.loads(self.full_graph_file.read_text(encoding="utf-8"))
        nodes = data.get("nodes", [])
        links = data.get("links", [])

        # Invariant 1: Zero dangling edges
        node_ids = {n["id"] for n in nodes}
        for link in links:
            self.assertIn(link["source"], node_ids)
            self.assertIn(link["target"], node_ids)

        # Invariant 2: fast-browser-use Rust source is present
        rust_nodes = [n for n in nodes if n.get("source_file", "").endswith(".rs")]
        self.assertGreater(len(rust_nodes), 1000, f"Expected >1000 Rust nodes in Full, found {len(rust_nodes)}")

    def test_architectural_traversal_when_present(self):
        if not self.core_graph_file.exists():
            self.skipTest(f"{self.core_graph_file} does not exist — run 'make graphify-core' to generate")

        path_result = graphify_views.find_shortest_path(
            self.core_graph_file, "RunLedger", "VerificationGate"
        )
        self.assertIsNotNone(path_result, "No path found between RunLedger and VerificationGate")
        hops, trace = path_result
        self.assertLessEqual(hops, 3, f"Path exceeded 3 hops: {trace}")


if __name__ == "__main__":
    unittest.main()
