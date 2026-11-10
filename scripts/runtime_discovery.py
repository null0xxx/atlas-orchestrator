"""Validate Atlas host discovery from native, non-model inventory responses.

B9 (#48): Atlas publishes exactly three skills on every host -- ``atlas``,
``atlas-weave`` and ``atlas-resume`` -- and nothing else. The old vendored catalogue,
its generated Codex/OpenCode adapter trees and the native ``grill-me``/``grilling``
overrides are gone; the bundled Matt Pocock Skills under ``references/upstream-skills/``
are non-discoverable references injected by ``scripts/activation_contract.py``, never
host skills.

The validator therefore holds two contracts:

1. The shipped tree (:func:`expected_identities`): ``runtimes/<host>/skill/`` holds
   exactly the three skill directories, and the Codex manifest's ``skills`` names only
   that directory. Any extra or missing directory is refused, by name.
2. A saved native inventory (:func:`validate_inventory`): exactly the three names,
   each enabled, distinct and located at its exact artifact inside the trusted
   installed root -- and NO other Atlas-owned name. A record is Atlas-owned when the
   Atlas Codex plugin carries it or its location resolves inside the trusted installed
   root; such a record with any other name is rejected as an unexpected Atlas identity.
   A same-named skill located elsewhere (the user's own, or a separately installed
   upstream plugin) is not Atlas's and is ignored.

Proof boundary: the validator judges the JSON it is given and the files under the
root the caller names; it does not fetch an inventory (``codex_list`` does, read-only)
and cannot see a skill a host failed to report.
"""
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
NATIVE = frozenset({"atlas", "atlas-weave", "atlas-resume"})
HOSTS = ("codex", "opencode")
CODEX_PLUGIN_ID = "atlas-orchestrator@atlas-orchestrator"
CODEX_MANIFEST_SKILLS = ["./runtimes/codex/skill/"]


def _shipped_skill_dirs(root: Path, host: str) -> set[str]:
    skill_root = root / "runtimes" / host / "skill"
    try:
        return {entry.name for entry in skill_root.iterdir() if entry.is_dir()}
    except OSError as exc:
        raise ValueError("missing shipped skill tree: %s" % skill_root) from exc


def expected_identities(root: Path = ROOT, host: str = "codex") -> dict[str, Path]:
    """The three deployed identities of ``host``, after proving the shipped tree."""
    if host not in HOSTS:
        raise ValueError("unknown host: %s" % host)
    shipped = _shipped_skill_dirs(root, host)
    missing = sorted(name for name in NATIVE
                     if name not in shipped or not (root / "runtimes" / host / "skill" / name / "SKILL.md").is_file())
    extra = sorted(shipped - NATIVE)
    if missing or extra:
        raise ValueError("shipped %s skill tree must hold exactly %s: missing=%s extra=%s"
                         % (host, sorted(NATIVE), missing, extra))
    if host == "codex":
        manifest = root / ".codex-plugin" / "plugin.json"
        try:
            skills = json.loads(manifest.read_text(encoding="utf-8")).get("skills")
        except (OSError, ValueError, AttributeError) as exc:
            raise ValueError("unreadable Codex manifest: %s" % manifest) from exc
        if skills != CODEX_MANIFEST_SKILLS:
            raise ValueError("Codex manifest skills must be exactly %s, found %r"
                             % (CODEX_MANIFEST_SKILLS, skills))
    return {name: Path("runtimes") / host / "skill" / name / "SKILL.md" for name in sorted(NATIVE)}


def expected_names(root: Path = ROOT, host: str = "codex") -> set[str]:
    return set(expected_identities(root, host))


def validate_names(names: set[str], root: Path = ROOT, host: str = "codex") -> dict[str, object]:
    """Pure name comparison; full proof requires validate_inventory()."""
    identities = expected_identities(root, host)
    missing, extra = sorted(set(identities) - names), sorted(names - set(identities))
    if missing or extra:
        raise ValueError("discovery mismatch: missing=%s extra=%s" % (missing, extra))
    return {"entries": len(names), "native": sorted(NATIVE)}


def _validate_installed_root(installed_root: Path, reference_root: Path, host: str,
                             identities: dict[str, Path]) -> Path:
    """The caller selects a trusted install; verify its exact current artifacts."""
    installed_root = installed_root.resolve(strict=True)
    reference_root = reference_root.resolve(strict=True)
    paths = list(identities.values())
    if host == "codex":
        paths.append(Path(".codex-plugin/plugin.json"))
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


def _inside_trusted_root(location, trusted: Path) -> bool:
    """True iff ``location`` is an absolute path that resolves inside ``trusted``."""
    if not isinstance(location, str) or not os.path.isabs(location):
        return False
    try:
        return Path(location).resolve().is_relative_to(trusted)
    except (OSError, RuntimeError):
        return False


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
    """Validate enabled, distinct identities, their owned artifact paths, and no extras."""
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
        seen = set()
        for skill in row["skills"]:
            name = skill.get("name")
            location = skill.get("path") if host == "codex" else skill.get("location")
            if host == "codex" and skill.get("pluginId") == CODEX_PLUGIN_ID:
                if not isinstance(name, str) or not name.startswith("atlas-orchestrator:"):
                    raise ValueError("invalid Atlas plugin identity: %s" % name)
                name = name.split(":", 1)[1]
                if name not in identities:
                    raise ValueError("unexpected Atlas identity: %s" % name)
                if skill.get("enabled") is not True:
                    raise ValueError("disabled or missing enabled state: %s" % name)
            elif host == "codex" or name not in identities:
                # Not carried by the Atlas plugin (Codex) or not an Atlas name
                # (OpenCode): Atlas-owned only if it lives inside the trusted root.
                if _inside_trusted_root(location, trusted):
                    raise ValueError("unexpected Atlas identity: %s (at %s)" % (name, location))
                continue  # built-in, user, or separately installed upstream skill
            elif "enabled" in skill and skill["enabled"] is not True:
                raise ValueError("disabled OpenCode identity: %s" % name)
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
        reports.append(validate_names(seen, reference_root, host))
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
