"""Validate Atlas host discovery from native, non-model inventory responses."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Direct-file and isolated (-I) invocation must resolve packaged modules from
# this trusted checkout, never the target project working directory.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
NATIVE = {"atlas", "atlas-weave", "atlas-resume", "grill-me", "grilling"}


def expected_identities(root: Path = ROOT, host: str = "codex") -> dict[str, Path]:
    """Derive deployed identities from manifest paths, with native precedence."""
    from scripts.catalogue import manifest_members, package_names
    if host not in {"codex", "opencode"}:
        raise ValueError("unknown host: %s" % host)
    registry = root / "references/skill-registry.json"
    manifest = root / "references/skills-manifest.json"
    names = package_names(registry)
    members = manifest_members(manifest)
    if len(names) != 116 or set(names) != set(members):
        raise ValueError("invalid authoritative package inventory")
    result = {}
    for package in names:
        for entry in members[package]:
            source = Path(entry["path"])
            if source.name == "SKILL.md":
                name = source.parent.name
                if name in NATIVE:
                    continue
                if name in result:
                    raise ValueError("duplicate authoritative identity: " + name)
                result[name] = Path("runtimes") / host / "catalogue" / source.relative_to("skills")
    result.update({name: Path("runtimes") / host / "skill" / name / "SKILL.md" for name in NATIVE})
    nested = [path for path in result.values()
              if path.parts[3:4] == ("gitlab-cli-skills",) and len(path.parts) == 6]
    if len(result) != 156 or len(nested) != 37:
        raise ValueError("authoritative identity inventory must contain 156 names and 37 nested entries")
    return result


def expected_names(root: Path = ROOT, host: str = "codex") -> set[str]:
    return set(expected_identities(root, host))


def validate_names(names: set[str], root: Path = ROOT, host: str = "codex") -> dict[str, object]:
    """Pure name comparison; full proof requires validate_inventory()."""
    identities = expected_identities(root, host)
    missing, extra = sorted(set(identities) - names), sorted(names - set(identities))
    if missing or extra:
        raise ValueError("discovery mismatch: missing=%s extra=%s" % (missing, extra))
    return {"entries": len(names), "nested": 37, "native": sorted(NATIVE)}


def _validate_installed_root(installed_root: Path, reference_root: Path, host: str,
                             identities: dict[str, Path]) -> Path:
    """The caller selects a trusted install; verify its exact current artifacts."""
    installed_root = installed_root.resolve(strict=True)
    reference_root = reference_root.resolve(strict=True)
    receipt = Path("runtimes") / host / "catalogue" / ".atlas-catalogue.json"
    paths = [receipt, Path("references/skill-registry.json"), Path("references/skills-manifest.json")]
    if host == "codex":
        paths.append(Path(".codex-plugin/plugin.json"))
    paths.extend(identities.values())
    for relative in paths:
        target = installed_root / relative
        try:
            resolved = target.resolve(strict=True)
            if not resolved.is_relative_to(installed_root):
                raise ValueError("installed artifact escapes trusted root: %s" % target)
            actual = hashlib.sha256(target.read_bytes()).digest()
            expected = hashlib.sha256((reference_root / relative).read_bytes()).digest()
        except OSError as exc:
            raise ValueError("missing installed artifact: %s" % target) from exc
        if actual != expected:
            raise ValueError("installed artifact differs from authoritative checkout: %s" % target)
    return installed_root


def _codex_rows(value) -> list[dict]:
    if isinstance(value, list):
        responses = [item for item in value if isinstance(item, dict)
                     and isinstance(item.get("result"), dict) and "data" in item["result"]]
        if len(responses) != 1:
            raise ValueError("expected one saved Codex skills/list response")
        value = responses[0]
    if not isinstance(value, dict) or "result" not in value or "data" not in value["result"]:
        raise ValueError("missing Codex skills/list response")
    rows = value["result"]["data"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty Codex skills/list response")
    return rows


def validate_inventory(value, host: str, installed_root: Path = ROOT,
                       reference_root: Path = ROOT) -> dict:
    """Validate enabled, distinct identities and actual owned artifact paths."""
    identities = expected_identities(reference_root, host)
    trusted = _validate_installed_root(installed_root, reference_root, host, identities)
    rows = _codex_rows(value) if host == "codex" else [{"cwd": "opencode", "errors": [], "skills": value}]
    reports = []
    cwds = set()
    for row in rows:
        if row.get("cwd") in cwds:
            raise ValueError("duplicate inventory cwd")
        cwds.add(row.get("cwd"))
        if row.get("errors") != []:
            raise ValueError("host reported skill errors: %s" % row.get("errors"))
        if not isinstance(row.get("skills"), list):
            raise ValueError("missing skill records")
        seen, nested = set(), set()
        for skill in row["skills"]:
            name = skill.get("name")
            if host == "codex":
                if skill.get("pluginId") != "atlas-orchestrator@atlas-orchestrator":
                    continue
                if not isinstance(name, str) or not name.startswith("atlas-orchestrator:"):
                    raise ValueError("invalid Atlas plugin identity: %s" % name)
                name = name.split(":", 1)[1]
                if skill.get("enabled") is not True:
                    raise ValueError("disabled or missing enabled state: %s" % name)
                location = skill.get("path")
            else:
                if name not in identities:
                    continue  # built-in and unrelated user skills
                if "enabled" in skill and skill["enabled"] is not True:
                    raise ValueError("disabled OpenCode identity: %s" % name)
                location = skill.get("location")
            if name not in identities:
                raise ValueError("unexpected Atlas identity: %s" % name)
            if name in seen:
                raise ValueError("duplicate skill identity: %s" % name)
            seen.add(name)
            if not isinstance(location, str) or not Path(location).is_absolute():
                raise ValueError("invalid skill location: %s" % name)
            try:
                actual_path = Path(location).resolve(strict=True)
                expected_path = (trusted / identities[name]).resolve(strict=True)
            except OSError as exc:
                raise ValueError("missing skill location: %s" % location) from exc
            if actual_path != expected_path:
                raise ValueError("skill path mismatch for %s: %s" % (name, location))
            relative = identities[name]
            if relative.parts[3:4] == ("gitlab-cli-skills",) and len(relative.parts) == 6:
                nested.add(name)
        report = validate_names(seen, reference_root, host)
        if len(nested) != 37:
            raise ValueError("returned inventory does not contain 37 valid nested identities")
        report["nested"] = len(nested)
        reports.append(report)
    return {**reports[0], "cwd_count": len(reports), "installed_root": str(trusted)}


def codex_list(codex: str, cwd: Path, env: dict[str, str], timeout: float = 20) -> list[dict]:
    """Bounded read-only inventory RPC; never starts a thread or model turn."""
    proc = subprocess.Popen([codex, "app-server", "--stdio"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=cwd)
    assert proc.stdin and proc.stdout
    buffer = b""
    deadline = time.monotonic() + timeout

    def send(value: dict) -> None:
        proc.stdin.write((json.dumps(value) + "\n").encode()); proc.stdin.flush()

    def response(request_id: int) -> dict:
        nonlocal buffer
        while True:
            if b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                value = json.loads(line)
                if value.get("id") == request_id:
                    if "error" in value:
                        raise RuntimeError("Codex inventory RPC failed: %s" % value["error"])
                    return value["result"]
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                raise TimeoutError("Codex inventory RPC timed out")
            data = os.read(proc.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError("Codex app-server closed before inventory response")
            buffer += data

    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "atlas-discovery", "version": "1"}}})
        response(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "skills/list", "params": {"cwds": [str(cwd.resolve())], "forceReload": True}})
        return response(2)["data"]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("host", choices=("codex", "opencode"))
    parser.add_argument("--input", type=Path, required=True, help="saved native inventory JSON")
    parser.add_argument("--installed-root", type=Path, default=ROOT,
                        help="explicit trusted Atlas checkout/plugin cache root; defaults to this checkout")
    args = parser.parse_args(argv)
    value = json.loads(args.input.read_text(encoding="utf-8"))
    result = validate_inventory(value, args.host, args.installed_root)
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
