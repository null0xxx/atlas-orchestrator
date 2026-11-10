"""Single source of truth and runner for dual-view Graphify architecture (WP-02).

Manages reproducible extraction and invariant verification for:
  - Core View: optimized AST view excluding third-party vendor trees,
    written to ``graphify-out/core/``.
  - Full View: complete ecosystem AST view retaining all vendor sources,
    written to ``graphify-out/full/``.
"""

from __future__ import annotations

import argparse
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

#: Third-party trees the Core view leaves out. Since B9 (#48) removed the vendored
#: catalogue (``skills/<vendor>/`` and the generated ``runtimes/<host>/catalogue/``
#: trees), the only third-party bytes left are the pinned Matt Pocock Skills
#: references, which hold no code.
CORE_EXCLUDES: tuple[str, ...] = (
    "references/upstream-skills/",
)

CORE_ORCHESTRATOR_MODULES: tuple[str, ...] = (
    "scripts/run_ledger.py",
    "scripts/fsm.py",
    "scripts/verdict.py",
    "scripts/verification_harness.py",
)


def build_graphify_cmd(
    view: str,
    repo_root: Path | str = ".",
) -> tuple[list[str], dict[str, str]]:
    """Construct the exact CLI arguments and environment variables for a view.

    Parameters:
        view: 'core' or 'full'.
        repo_root: Target repository root path.

    Returns:
        A tuple of (command_argv_list, environment_dict).

    Raises:
        ValueError: If view is not 'core' or 'full'.
    """
    view = view.lower().strip()
    if view not in ("core", "full"):
        raise ValueError(f"Invalid view: {view!r}. Must be 'core' or 'full'.")

    root_str = str(repo_root)
    cmd = [
        "graphify",
        "extract",
        root_str,
        "--no-viz",
        "--force",
        "--allow-dedup-shrink",
    ]

    if view == "core":
        for pattern in CORE_EXCLUDES:
            cmd.extend(["--exclude", pattern])

    env = {
        "GRAPHIFY_BACKEND": "none",
        "GRAPHIFY_OUT": f"graphify-out/{view}",
    }

    return cmd, env


def run_view(
    view: str,
    repo_root: Path | str = ".",
    *,
    check: bool = True,
) -> int:
    """Execute Graphify extraction for the specified view.

    Parameters:
        view: 'core' or 'full'.
        repo_root: Target repository root path.
        check: If True, raise CalledProcessError on non-zero exit code.

    Returns:
        Process exit code.
    """
    cmd, custom_env = build_graphify_cmd(view, repo_root=repo_root)
    env = os.environ.copy()
    env.update(custom_env)

    print(f"==> Running Graphify [{view.upper()}] view...")
    print(f"    GRAPHIFY_OUT={custom_env['GRAPHIFY_OUT']}")
    print(f"    Command: {' '.join(cmd)}")

    result = subprocess.run(cmd, env=env, cwd=str(repo_root))
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd)
    return result.returncode


def find_shortest_path(
    graph_path: Path | str,
    start_symbol: str,
    target_symbol: str,
) -> tuple[int, list[str]] | None:
    """Find shortest path between two symbols in graph.json using BFS."""
    path = Path(graph_path)
    if not path.exists():
        return None

    data = json.loads(path.read_text(encoding="utf-8"))
    nodes = data.get("nodes", [])
    links = data.get("links", [])

    # Map candidate IDs by id, label, or symbol name
    start_ids: set[str] = set()
    target_ids: set[str] = set()

    adj: dict[str, list[str]] = {}
    for node in nodes:
        nid = node.get("id")
        if not nid:
            continue
        adj[nid] = []
        name = node.get("name") or node.get("label") or nid
        if start_symbol in (nid, name):
            start_ids.add(nid)
        if target_symbol in (nid, name):
            target_ids.add(nid)

    for link in links:
        src = link.get("source")
        tgt = link.get("target")
        if src in adj and tgt in adj:
            adj[src].append(tgt)
            adj[tgt].append(src)  # undirected traversal

    if not start_ids or not target_ids:
        return None

    # Multi-source BFS
    queue: deque[tuple[str, list[str]]] = deque((s, [s]) for s in start_ids)
    visited: set[str] = set(start_ids)

    while queue:
        curr, path_nodes = queue.popleft()
        if curr in target_ids:
            return (len(path_nodes) - 1, path_nodes)

        for neighbor in adj.get(curr, []):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append((neighbor, path_nodes + [neighbor]))

    return None


def verify_invariants(
    view: str,
    repo_root: Path | str = ".",
) -> dict[str, Any]:
    """Verify structural invariants for a generated view."""
    view = view.lower().strip()
    if view not in ("core", "full"):
        raise ValueError(f"Invalid view: {view!r}. Must be 'core' or 'full'.")

    root = Path(repo_root)
    graph_file = root / "graphify-out" / view / "graph.json"

    if not graph_file.exists():
        raise FileNotFoundError(f"Graph file not found: {graph_file}")

    data = json.loads(graph_file.read_text(encoding="utf-8"))
    nodes = data.get("nodes", [])
    links = data.get("links", [])

    node_ids = {n["id"] for n in nodes}
    dangling_sources = [link["source"] for link in links if link["source"] not in node_ids]
    dangling_targets = [link["target"] for link in links if link["target"] not in node_ids]
    total_dangling = len(dangling_sources) + len(dangling_targets)

    rust_nodes = [n for n in nodes if n.get("source_file", "").endswith(".rs")]
    found_files = {n.get("source_file") for n in nodes if n.get("source_file")}

    report: dict[str, Any] = {
        "view": view,
        "graph_file": str(graph_file),
        "total_nodes": len(nodes),
        "total_edges": len(links),
        "dangling_edges": total_dangling,
        "rust_nodes": len(rust_nodes),
    }

    if view == "core":
        report["rust_nodes_ok"] = (len(rust_nodes) == 0)
        report["core_modules_ok"] = all(mod in found_files for mod in CORE_ORCHESTRATOR_MODULES)
        report["skill_entrypoints_ok"] = (
            "skills/fast-browser-use/package.json" in found_files
            and (root / "skills/fast-browser-use/SKILL.md").exists()
        )
        path_res = find_shortest_path(graph_file, "RunLedger", "VerificationGate")
        report["architectural_path_ok"] = (path_res is not None and path_res[0] <= 3)
        report["status"] = (
            total_dangling == 0
            and report["rust_nodes_ok"]
            and report["core_modules_ok"]
            and report["skill_entrypoints_ok"]
            and report["architectural_path_ok"]
        )
    elif view == "full":
        report["rust_nodes_ok"] = (len(rust_nodes) > 1000)
        report["status"] = (total_dangling == 0 and report["rust_nodes_ok"])

    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running and verifying dual-view Graphify extractions."""
    parser = argparse.ArgumentParser(description="Graphify Dual-View Tooling Runner (WP-02)")
    parser.add_argument(
        "--view",
        choices=["core", "full", "both"],
        default="core",
        help="Which view to generate (default: core)",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Target repository root (default: .)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify invariants on generated artifacts",
    )

    args = parser.parse_args(argv)
    views_to_run = ["core", "full"] if args.view == "both" else [args.view]

    for v in views_to_run:
        rc = run_view(v, repo_root=args.repo_root)
        if rc != 0:
            return rc

        if args.verify:
            res = verify_invariants(v, repo_root=args.repo_root)
            print(f"[{v.upper()} Invariants]: {res}")
            if not res.get("status"):
                print(f"FAILED: Invariant checks failed for {v} view", file=sys.stderr)
                return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
