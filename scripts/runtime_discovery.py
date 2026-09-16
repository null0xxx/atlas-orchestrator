"""Validate Atlas host discovery from native, non-model inventory responses."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = {"atlas", "atlas-weave", "atlas-resume", "grill-me", "grilling"}


def expected_names(root: Path = ROOT, host: str = "codex") -> set[str]:
    base = root / "runtimes" / host
    return {path.parent.name for path in (base / "catalogue").rglob("SKILL.md")} | {
        path.parent.name for path in (base / "skill").glob("*/SKILL.md")}


def validate_names(names: set[str], root: Path = ROOT, host: str = "codex") -> dict[str, object]:
    expected = expected_names(root, host)
    missing, extra = sorted(expected - names), sorted(names - expected)
    if missing or extra:
        raise ValueError("discovery mismatch: missing=%s extra=%s" % (missing, extra))
    nested = len(list((root / "runtimes" / host / "catalogue" / "gitlab-cli-skills").glob("*/SKILL.md")))
    return {"entries": len(names), "nested": nested, "native": sorted(NATIVE)}


def codex_list(codex: str, cwd: Path, env: dict[str, str]) -> list[dict]:
    proc = subprocess.Popen([codex, "app-server", "--stdio"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    assert proc.stdin and proc.stdout
    def send(value: dict) -> None:
        proc.stdin.write(json.dumps(value) + "\n"); proc.stdin.flush()
    def receive() -> dict:
        line = proc.stdout.readline()
        if not line: raise RuntimeError("Codex app-server closed before skills/list")
        return json.loads(line)
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "atlas-discovery", "version": "1"}}})
        while receive().get("id") != 1: pass
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "skills/list", "params": {"cwds": [str(cwd.resolve())], "forceReload": True}})
        while True:
            value = receive()
            if value.get("id") == 2:
                return value["result"]["data"]
    finally:
        proc.terminate(); proc.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("host", choices=("codex", "opencode"))
    parser.add_argument("--input", type=Path, required=True, help="saved native inventory JSON")
    args = parser.parse_args(argv)
    value = json.loads(args.input.read_text(encoding="utf-8"))
    if args.host == "codex":
        rows = value[-1]["result"]["data"] if isinstance(value, list) else value["result"]["data"]
        errors = [error for row in rows for error in row["errors"]]
        names = {skill["name"].split(":", 1)[1] for row in rows for skill in row["skills"]
                 if skill.get("pluginId") == "atlas-orchestrator@atlas-orchestrator"}
    else:
        errors = []
        # OpenCode includes built-ins in this inventory. Its location is a
        # temporary host-config link, so select Atlas by the authoritative
        # generated/native name set rather than brittle absolute paths.
        names = {item["name"] for item in value} & expected_names(host="opencode")
    if errors: raise ValueError("host reported skill errors: %s" % errors)
    result = validate_names(names, host=args.host)
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
